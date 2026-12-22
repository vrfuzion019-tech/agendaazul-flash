from datetime import datetime, timedelta

import pytest
from cryptography.fernet import Fernet
from telethon import types

from server import agent, telelogin
from server.domain import BRT, matches, now, price_for, refund_for

AT = datetime(2026, 1, 2, 15, tzinfo=BRT)


def test_early_and_cutoff():
    assert price_for(AT, AT + timedelta(days=1)) == 6000
    assert price_for(AT, AT + timedelta(hours=1)) == 7000
    assert price_for(AT + timedelta(seconds=1), AT + timedelta(hours=1)) == 7500
    with pytest.raises(ValueError):
        price_for(AT, AT)


@pytest.mark.parametrize(
    "position,expected",
    [(1, 0), (32, 0), (33, 3750), (37, 3750), (38, 7500), (150, 7500)],
)
def test_refund(position, expected):
    assert refund_for(7500, position) == expected


def test_text_is_exact_and_scoped():
    rule = {
        "mode": "ok",
        "guide": 7,
        "chat_id": -980,
        "trigger_text": "ok",
        "scheduled": AT,
    }
    assert matches(rule, -980, 7, "  OK ", AT)
    # figurinha/imagem da guia também autoriza
    assert matches(rule, -980, 7, "", AT, has_media=True)
    for args in [
        (-980, 8, "OK", AT),
        (-970, 7, "OK", AT),
        (-980, 7, "não ok", AT),
        (-980, 7, "OK", AT - timedelta(seconds=1)),
        (-980, 7, "OK", AT + timedelta(minutes=10)),
    ]:
        assert not matches(rule, *args)
    # mídia de outra pessoa não autoriza
    assert not matches(rule, -980, 8, "", AT, has_media=True)


def test_ignores_draft_until_next_reopening():
    door = agent.Opening(AT)
    door.observe(False, AT - timedelta(minutes=2))
    door.observe(True, AT - timedelta(seconds=10), True)
    door.observe(True, AT)
    assert not door.signal.is_set()
    door.observe(False, AT)
    assert not door.signal.is_set()
    door.observe(True, AT + timedelta(seconds=1), True)
    assert door.signal.is_set()
    assert not agent.opened(types.ChatBannedRights(until_date=None, send_plain=True))
    assert agent.opened(types.ChatBannedRights(until_date=None))


def test_vault_isolated(monkeypatch):
    monkeypatch.setenv("SESSION_KEY", Fernet.generate_key().decode())
    encrypted = telelogin.encrypt_session("synthetic-sensitive-value")
    assert "synthetic-sensitive-value" not in encrypted
    assert telelogin.decrypt_session(encrypted) == "synthetic-sensitive-value"
    monkeypatch.setenv("SESSION_KEY", Fernet.generate_key().decode())
    with pytest.raises(ValueError):
        telelogin.decrypt_session(encrypted)


class FakeTelegram:
    def __init__(self, fail=False):
        self.sent = []
        self.fail = fail

    async def connect(self):
        return True

    @property
    def disconnected(self):
        import asyncio
        return asyncio.get_running_loop().create_future()

    async def get_me(self):
        return True

    async def get_entity(self, target):
        return types.Chat(
            id=7,
            title="Grupo",
            photo=types.ChatPhotoEmpty(),
            participants_count=3,
            date=AT,
            version=1,
        )

    def is_connected(self):
        return True

    async def __call__(self, request):
        self.sent.append((agent.utils.get_peer_id(request.peer), request.message))
        if self.fail:
            raise ConnectionError()
        return True

    async def disconnect(self):
        return True


@pytest.mark.parametrize("fail,expected", [(False, "sent"), (True, "uncertain")])
async def test_one_attempt_only(monkeypatch, fail, expected):
    client = FakeTelegram(fail)
    monkeypatch.setattr(agent, "telegram_client", lambda session: client)
    monkeypatch.setattr(agent, "decrypt_session", lambda session: "placeholder")
    calls = []

    async def fake_claim(pool, bid):
        calls.append(("claim", None))
        return True

    async def fake_report(pool, bid, outcome, reason=None):
        calls.append(("result", outcome))

    await agent.run_one(None, {
        "id": "test", "session_enc": "placeholder", "scheduled": now(),
        "chat_id": -7, "body": "visita", "mode": "clock",
    }, claim_fn=fake_claim, report_fn=fake_report)
    assert calls == [("claim", None), ("result", expected)]
    assert client.sent == [(-7, "visita")]


async def test_ok_handler_rejects_other_guide_and_forwards():
    import asyncio
    from types import SimpleNamespace

    registered = asyncio.Event()

    class Client:
        def on(self, builder):
            def attach(func):
                self.handler = func
                registered.set()
                return func

            return attach

    client = Client()
    rule = {"mode": "ok", "guide": 7, "chat_id": -9, "trigger_text": "OK", "scheduled": AT}
    task = asyncio.create_task(agent.wait_trigger(client, types.InputPeerChat(9), rule))
    await asyncio.wait_for(registered.wait(), 1)
    event = SimpleNamespace(
        message=SimpleNamespace(fwd_from=True),
        chat_id=-9,
        sender_id=7,
        raw_text="ok",
        date=AT,
    )
    await client.handler(event)
    assert not task.done()
    event.message.fwd_from = None
    event.sender_id = 8
    await client.handler(event)
    await asyncio.sleep(0)
    assert not task.done()
    event.sender_id = 7
    await client.handler(event)
    await asyncio.wait_for(task, 1)


async def test_closed_waits_for_actual_reopening():
    import asyncio
    from types import SimpleNamespace
    ready=asyncio.Event()

    class Client:
        def __init__(self):
            self.handlers=[]
            self.calls=0

        def on(self, builder):
            def register(func):
                self.handlers.append(func)
                return func
            return register

        async def __call__(self, request):
            self.calls+=1
            # baseline group is closed
            chat=types.Chat(id=9,title="Grupo",photo=types.ChatPhotoEmpty(),participants_count=3,
                            date=now(),version=1,default_banned_rights=types.ChatBannedRights(until_date=None,send_messages=True))
            return SimpleNamespace(chats=[chat])

    c=Client()
    at=now()+timedelta(seconds=.2)
    rule={"mode":"closed","chat_id":-9,"scheduled":at}
    async def mark(): ready.set()
    task=asyncio.create_task(agent.wait_trigger(c,types.InputPeerChat(9),rule,ready=mark))
    await asyncio.wait_for(ready.wait(),1)
    assert c.calls==1
    # Wrong group and early opening never authorize.
    await c.handlers[0](SimpleNamespace(peer=types.PeerChat(99),default_banned_rights=types.ChatBannedRights(until_date=None)))
    await c.handlers[0](SimpleNamespace(peer=types.PeerChat(9),default_banned_rights=types.ChatBannedRights(until_date=None)))
    assert not task.done()
    await c.handlers[0](SimpleNamespace(peer=types.PeerChat(9),default_banned_rights=types.ChatBannedRights(until_date=None,send_messages=True)))
    await asyncio.sleep(.25)
    assert not task.done()
    await c.handlers[0](SimpleNamespace(peer=types.PeerChat(9),default_banned_rights=types.ChatBannedRights(until_date=None)))
    await asyncio.wait_for(task,1)


async def test_clock_does_not_dispatch_early():
    import asyncio
    at=now()+timedelta(milliseconds=45)
    await asyncio.wait_for(agent.wait_clock(at),1)
    assert now()>=at


async def test_claim_rejection_never_sends(monkeypatch):
    client=FakeTelegram()
    monkeypatch.setattr(agent,"telegram_client",lambda _:client)
    monkeypatch.setattr(agent,"decrypt_session",lambda _:"test")
    async def rejected(pool,bid): return False
    async def report(*args): raise AssertionError("cancelled or claimed elsewhere; do not overwrite")
    await agent.run_one(None, {"id":"test","session_enc":"x","scheduled":now(),"chat_id":-7,
                       "body":"test","mode":"clock"},claim_fn=rejected,report_fn=report)
    assert not client.sent
