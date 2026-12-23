import asyncio
from datetime import timedelta
from types import SimpleNamespace as NS

import pytest
from telethon import types

from server import agent
from server.domain import now

TARGET=types.InputPeerChannel(123,55)
CHAT=-1000000000123

def rights(closed):
    return types.ChatBannedRights(until_date=None,send_messages=closed)

def signal(at,text="OK",sticker=False):
    return NS(chat_id=CHAT,sender_id=42,date=at,raw_text=text,
              message=NS(sticker=sticker,fwd_from=None,media=sticker),out=False)

def test_bounded_hint():
    t=now()
    rule=dict(mode="closed",scheduled=t+timedelta(seconds=60),chat_id=CHAT,guide=42)
    assert agent.is_closed_hint(rule,signal(t," ok "),t)
    assert agent.is_closed_hint(rule,signal(t,"",True),t)
    for field,value in (("out",True),("chat_id",0),("sender_id",0),
                        ("date",t-timedelta(seconds=13)),("raw_text","ok amanhã")):
        e=signal(t)
        setattr(e,field,value)
        assert not agent.is_closed_hint(rule,e,t)
    e=signal(t)
    e.message.fwd_from=True
    assert not agent.is_closed_hint(rule,e,t)
    for seconds in (180,10,0,-10):
        rule["scheduled"]=t+timedelta(seconds=seconds)
        assert not agent.is_closed_hint(rule,signal(t),t)

class Group:
    def __init__(self):
        self.handlers=[]
        self.closed=True
        self.calls=0
        self.checked=asyncio.Event()
        self.fail=False

    def on(self,builder):
        return self.handlers.append

    async def read(self,client,target):
        assert target==TARGET
        self.calls+=1
        if self.calls>1:
            self.checked.set()
            if self.fail:
                raise TimeoutError
        return rights(self.closed)

    async def update(self,closed):
        self.closed=closed
        await self.handlers[0](NS(peer=types.PeerChannel(123),default_banned_rights=rights(closed)))

@pytest.mark.parametrize("kind",["texto","figurinha","falha","ausente","aberto"])
async def test_rehearsal(monkeypatch,kind):
    group=Group()
    when=now()+timedelta(minutes=5)
    clock=[when-timedelta(minutes=5)]
    monkeypatch.setattr(agent,"now",lambda:clock[0])
    monkeypatch.setattr(agent,"default_rights",group.read)
    rule=dict(mode="closed",chat_id=CHAT,scheduled=when)
    ready=asyncio.Event()
    async def mark():
        ready.set()
    task=asyncio.create_task(agent.wait_trigger(group,TARGET,rule,mark))
    try:
        await asyncio.wait_for(ready.wait(),1)
        await group.handlers[2](signal(clock[0]))
        await group.update(False)
        assert not task.done() and group.calls==1
        if kind in ("falha","ausente"):
            await group.update(True)
        elif kind!="aberto":
            group.closed=True  # fechamento efetivo sem atualização para o worker
        clock[0]=when-timedelta(seconds=60)
        if kind!="ausente":
            group.fail=kind=="falha"
            e=signal(clock[0],"OK" if kind=="texto" else "",kind!="texto")
            for _ in range(5):
                await group.handlers[2](e)
            await asyncio.wait_for(group.checked.wait(),1)
            assert group.calls==2
        assert not task.done()
        clock[0]=when
        await group.update(False)
        if kind=="aberto":
            await asyncio.sleep(.02)
            assert not task.done()
            await group.update(True)
            await group.update(False)
        await asyncio.wait_for(task,.5)
        assert rule["_source"]=="permissoes"
        assert rule["_hint"]==(kind!="ausente")
    finally:
        task.cancel()
        await asyncio.gather(task,return_exceptions=True)
    assert not agent._waiting

async def test_final_without_hint(monkeypatch):
    group=Group()
    group.closed=False
    monkeypatch.setattr(agent,"default_rights",group.read)
    when=now()+timedelta(seconds=4)
    clock=[when-timedelta(seconds=4)]
    monkeypatch.setattr(agent,"now",lambda:clock[0])
    async def ready():
        group.closed=True
    rule=dict(mode="closed",chat_id=CHAT,scheduled=when)
    task=asyncio.create_task(agent.wait_trigger(group,TARGET,rule,ready))
    await asyncio.wait_for(group.checked.wait(),1)
    assert not task.done()
    clock[0]=when
    await group.update(False)
    await asyncio.wait_for(task,.5)
    assert not rule["_hint"]
