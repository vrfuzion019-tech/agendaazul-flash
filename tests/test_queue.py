import asyncio
from datetime import timedelta
from types import SimpleNamespace as NS
from telethon import types, functions
from server import agent,api
from server.domain import now
from test_unified import add
from test_reliability import make, Sim, started

pytest_plugins = ["test_reliability"]


async def test_mixed_queue(env,monkeypatch):
    at=now()+timedelta(seconds=.4)
    bid=await make(env,at,"closed",-17)
    mid,aid=await add(env.pool,at)
    orig=Sim.__call__
    async def send(self,req):
        res=await orig(self,req)
        if isinstance(req,functions.messages.SendMessageRequest):
            return types.UpdateShortSentMessage(id=160 if req.message=="Mensagem salva" else 161,pts=1,pts_count=1,date=now())
        return res
    async def history(self,target,offset_id,limit):
        for i in range(offset_id-1,100,-1):
            yield NS(id=i,date=at)
    monkeypatch.setattr(Sim,"__call__",send)
    monkeypatch.setattr(Sim,"iter_messages",history,raising=False)
    task1=asyncio.create_task(agent.run_one(env.pool,(await agent.fetch_due(env.pool))[0]))
    task2=asyncio.create_task(agent.run_personal(env.pool,mid,aid))
    await started(env,2)
    await agent.wait_clock(at)
    await env.clients[0].change(False)
    await asyncio.wait_for(asyncio.gather(task1,task2),2)
    assert env.sent==[17,17] and not agent._waiting
    for table,key in [("bookings",bid),("personal_messages",mid)]:
        assert await env.pool.fetchval(f"SELECT sent_message_id FROM {table} WHERE id=$1",key)==(160 if key==mid else 161)
        await env.pool.execute(f"UPDATE {table} SET finished=now()-interval '5 minutes' WHERE id=$1",key)
    monkeypatch.setattr(agent,"POSITION_SWEEP_SECONDS",.1)
    stop=asyncio.Event()
    worker=asyncio.create_task(agent.recover_positions(env.pool,stop))
    try:
        async with asyncio.timeout(2):
            while not await env.pool.fetchval("SELECT detected_position FROM personal_messages"):
                await asyncio.sleep(.02)
    finally:
        stop.set()
        await worker
    async with env.pool.acquire() as c:
        assert (await api.saved_details(mid,c))["detected_position"]==60
        assert (await api.get_booking(bid,c))["detected_position"]==61
    await agent.record_position(env.pool,bid,161,None)
    assert await env.pool.fetchval("SELECT detected_position FROM bookings")==61


async def test_open_while_permission_rpc_in_progress(env,monkeypatch):
    """A consulta auxiliar não pode bloquear um evento de abertura."""
    blocked=asyncio.Event()
    orig=Sim.__call__
    calls=0
    async def slow(self,req):
        nonlocal calls
        if isinstance(req,functions.messages.GetChatsRequest):
            calls+=1
            if calls==2:
                blocked.set()
                await asyncio.sleep(5)
        return await orig(self,req)
    monkeypatch.setattr(Sim,"__call__",slow)
    await make(env,now()+timedelta(seconds=.25),"closed",-17)
    rule=(await agent.fetch_due(env.pool))[0]
    task=asyncio.create_task(agent.run_one(env.pool,rule))
    await asyncio.wait_for(blocked.wait(),2)
    await env.clients[0].change(False)
    await asyncio.wait_for(task,.8)
    assert env.sent==[17] and not agent._waiting
