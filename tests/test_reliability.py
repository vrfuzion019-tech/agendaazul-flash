"""Delivery regressions, isolated PostgreSQL and synthetic Telegram only."""

import asyncio
import os
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace as NS
from uuid import uuid4

import asyncpg
import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from telethon import functions, types

from server import agent, api, preflight
from server.domain import now


class Sim:
    def __init__(self, env):
        self.env = env
        env.clients.append(self)
        self.disconnected = asyncio.get_running_loop().create_future()
        self.handlers = []

    def on(self, _):
        return self.handlers.append

    async def connect(self):
        if self.env.fail:
            self.env.fail -= 1
            raise TimeoutError

    async def get_me(self):
        return True

    def is_connected(self):
        return not self.disconnected.done()

    async def disconnect(self):
        if self.is_connected():
            self.disconnected.set_result(None)

    async def get_entity(self, t):
        self.ident = t.chat_id
        return types.Chat(
            id=t.chat_id,
            title="Grupo",
            photo=types.ChatPhotoEmpty(),
            participants_count=4,
            date=now(),
            version=1,
            default_banned_rights=types.ChatBannedRights(
                until_date=None, send_messages=True
            ),
        )

    async def __call__(self, req):
        if isinstance(req, functions.messages.GetChatsRequest):
            return NS(chats=[await self.get_entity(NS(chat_id=req.id[0]))])
        assert isinstance(req, functions.messages.SendMessageRequest)
        self.env.sent.append(req.peer.chat_id)
        if self.env.hook:
            await self.env.hook()

    async def change(self, closed):
        await self.handlers[0](
            NS(
                peer=types.PeerChat(self.ident),
                default_banned_rights=types.ChatBannedRights(
                    until_date=None, send_messages=closed
                ),
            )
        )


@pytest.fixture
async def env(monkeypatch):
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL ausente")
    assert url.endswith("_test")
    schema = "sim_" + uuid4().hex
    c = await asyncpg.connect(url)
    await c.execute("CREATE SCHEMA " + schema)
    try:
        async with asyncpg.create_pool(
            url, min_size=1, max_size=8, server_settings={"search_path": schema}
        ) as pool:
            await pool.execute(Path("server/schema.sql").read_text())
            e = NS(pool=pool, clients=[], sent=[], fail=0, hook=None)
            monkeypatch.setattr(agent, "telegram_client", lambda _: Sim(e))
            monkeypatch.setattr(agent, "decrypt_session", lambda _: "fake")
            monkeypatch.setattr(api, "DEMO", False)
            yield e
    finally:
        await c.execute("DROP SCHEMA " + schema + " CASCADE")
        await c.close()


async def make(e, when, mode="clock", target=-17):
    cid = await e.pool.fetchval(
        "INSERT INTO customers(name,phone) VALUES('Teste',$1) RETURNING id",
        str(uuid4()),
    )
    return await e.pool.fetchval(
        """INSERT INTO bookings(customer,scheduled,price,state,paid,consent,
        delivery,session_enc,chat_id,body,mode,guide,trigger_text)
        VALUES($1,$2,6000,'linked',now(),now(),'managed','fake',$3,'teste',$4,123,'OK') RETURNING id""",
        cid,
        when,
        target,
        mode,
    )


async def started(e, n):
    async with asyncio.timeout(3):
        while len([c for c in e.clients if c.handlers]) < n:
            await asyncio.sleep(0.005)


async def test_three_closed(env):
    when = now() + timedelta(seconds=0.5)
    for target in [-17, -18, -19]:
        await make(env, when, "closed", target)
    tasks = [
        asyncio.create_task(agent.run_one(env.pool, r))
        for r in await agent.fetch_due(env.pool)
    ]
    await started(env, 3)
    for client in env.clients:
        await client.change(False)
        await client.change(True)
    await agent.wait_clock(when)
    assert not env.sent
    for client in env.clients:
        await client.change(False)
        await client.change(False)
    await asyncio.wait_for(asyncio.gather(*tasks), 3)
    assert sorted(env.sent) == [17, 18, 19]
    assert (
        await env.pool.fetchval("SELECT count(*) FROM bookings WHERE state='sent'") == 3
    )


@pytest.mark.parametrize("signal", ["text", "photo", "sticker"])
async def test_ok(env, signal):
    await make(env, now(), "ok")
    task = asyncio.create_task(
        agent.run_one(env.pool, (await agent.fetch_due(env.pool))[0])
    )
    await started(env, 1)
    handler = env.clients[0].handlers[0]
    msg = NS(fwd_from=None, document=True, media=True)
    event = NS(message=msg, chat_id=-17, sender_id=123, raw_text="OK", date=now())
    await handler(event)
    await asyncio.sleep(0.05)
    assert not env.sent and not task.done()
    msg.document = msg.media = None
    if signal != "text":
        event.raw_text = ""
        setattr(msg, signal, True)
    await handler(event)
    await asyncio.wait_for(task, 3)
    assert env.sent == [17]


@pytest.mark.parametrize("scenario", ["retry", "timeout", "revoke", "lost", "edit"])
async def test_delivery(env, scenario, monkeypatch):
    bid = await make(env, now())
    rule = (await agent.fetch_due(env.pool))[0]
    expected = "sent"
    if scenario in ("retry", "timeout"):
        env.fail = 1
        if scenario == "timeout":
            monkeypatch.setattr(agent, "GRACE", timedelta(seconds=0.8))
            expected = "failed"
    elif scenario == "edit":
        await env.pool.execute("UPDATE bookings SET body='new' WHERE id=$1", bid)
        expected = "linked"
    else:

        async def hook():
            if scenario == "lost":
                raise ConnectionError
            async with env.pool.acquire() as c:
                result = await api.revoke_session(bid, c)
                assert result["state"] == "sending"

        env.hook = hook
        if scenario == "lost":
            expected = "uncertain"
    await asyncio.wait_for(agent.run_one(env.pool, rule), 5)
    row = await env.pool.fetchrow("SELECT * FROM bookings WHERE id=$1", bid)
    assert row["state"] == expected
    assert env.sent == ([] if scenario in ("timeout", "edit") else [17])
    if scenario in ("timeout", "lost"):
        assert row["reason"] == "network"
    if scenario != "edit":
        assert row["session_enc"] is None


@pytest.mark.parametrize("action", ["resolve_sent", "resolve_failed"])
async def test_stale(env, action):
    bid = await make(env, now())
    async with env.pool.acquire() as c:
        await c.execute(
            "UPDATE bookings SET state='sending',claimed=now()-interval '2 min'"
        )
        await api.expire(c)
        row = await c.fetchrow("SELECT * FROM bookings")
        assert row["state"] == "uncertain" and row["session_enc"] is None
        await api.update(bid, api.Action(action=action), c)
        assert await c.fetchval("SELECT state FROM bookings") == action.split("_")[1]


async def test_group(env, monkeypatch):
    async def groups(_):
        return [dict(id="-17", name="Real", access_hash=None)]

    monkeypatch.setattr(api.telelogin, "list_groups", groups)
    bid = await make(env, now() + timedelta(hours=1), target=None)
    await env.pool.execute("UPDATE bookings SET group_name='Digitado' WHERE id=$1", bid)
    with pytest.raises(ValidationError):
        api.SelectGroup(chat_id=0)
    async with env.pool.acquire() as c:
        with pytest.raises(HTTPException):
            await api.set_group(bid, api.SelectGroup(chat_id=-18), c)
        await api.set_group(
            bid, api.SelectGroup(chat_id=-17, name="Fake", access_hash=99), c
        )
        assert tuple(
            await c.fetchrow("SELECT chat_id,group_name,access_hash FROM bookings")
        ) == (-17, "Digitado", None)
        row = await api.get_booking(bid, c)
        assert (
            row["requested_group"],
            row["destination_name"],
            row["destination_id"],
        ) == ("Digitado", "Real", "-17")
        for term in ("Digitado", "Real", "-17"):
            data = await api.panel(
                now().date(), now().date() + timedelta(days=1), q=term, c=c
            )
            assert (
                data["rows"][0]["destination_name"]
                == data["upcoming"]["destination_name"]
                == "Real"
            )
        with pytest.raises(HTTPException):
            await api.update(bid, api.Action(action="edit", group_name="Fake"), c)
        assert (await api.booking_groups(bid, c))["target_present"]


async def test_check(env):
    when = now() + timedelta(hours=1)
    bid = await make(env, when)
    await preflight.check_one(
        env.pool,
        {"id": bid, "owner": bid},
        timedelta(minutes=7),
        agent.telegram_client,
        agent.classify_check,
    )
    async with env.pool.acquire() as c:
        assert (await api.get_booking(bid, c))["check_status"] == "ok"
        assert await c.fetchval(
            "SELECT next_check FROM session_checks"
        ) == when - timedelta(minutes=15)
    assert not env.sent


async def test_reconnect_during_listen(env):
    await make(env, now(), "closed")
    task = asyncio.create_task(
        agent.run_one(env.pool, (await agent.fetch_due(env.pool))[0])
    )
    await started(env, 1)
    await env.clients[0].disconnect()
    await started(env, 2)
    await env.clients[1].change(False)
    await asyncio.wait_for(task, 3)
    assert env.sent == [17]


async def test_claim_race(env):
    bid = await make(env, now())
    rule = (await agent.fetch_due(env.pool))[0]
    outcomes = await asyncio.gather(
        *(agent.claim(env.pool, bid, rule["revision"]) for _ in range(30))
    )
    assert sum(outcomes) == 1
    await env.pool.execute("UPDATE bookings SET claimed=now()-interval '100 seconds'")
    await agent.personal_due(env.pool)
    assert tuple(await env.pool.fetchrow("SELECT state,session_enc FROM bookings")) == (
        "uncertain",
        None,
    )


async def test_cancel_during_connection_retry(env):
    bid = await make(env, now())
    env.fail = 1
    task = asyncio.create_task(
        agent.run_one(env.pool, (await agent.fetch_due(env.pool))[0])
    )
    async with asyncio.timeout(2):
        while not env.clients:
            await asyncio.sleep(0.005)
    async with env.pool.acquire() as c:
        await api.update(bid, api.Action(action="cancel"), c)
    await asyncio.wait_for(task, 3)
    assert not env.sent
    assert await env.pool.fetchval("SELECT state FROM bookings") == "cancelled"


async def test_legacy_group(env, monkeypatch):
    bid = await make(env, now() + timedelta(hours=1))

    async def groups(_):
        return [dict(id="-18", name="Outro"), dict(id="-17", name="Destino")]

    monkeypatch.setattr(api.telelogin, "list_groups", groups)
    async with env.pool.acquire() as c:
        await c.execute("UPDATE bookings SET group_name='Original'")
        rev = await c.fetchval("SELECT xmin::text FROM bookings")
        await c.execute(Path("server/schema.sql").read_text())
        old = await api.get_booking(bid, c)
        assert old["destination_id"] == "-17" and old["destination_name"] is None
        await api.check_destination(bid, c)
        checked = await api.get_booking(bid, c)
        assert (
            checked["destination_name"] == "Destino"
            and checked["requested_group"] == "Original"
        )
        assert await c.fetchval("SELECT xmin::text FROM bookings") == rev
        await api.revoke_session(bid, c)
        revoked = await api.get_booking(bid, c)
        assert revoked["destination_id"] is None and revoked["destination_name"] is None


async def test_legacy_history(env):
    bid = await make(env, now() + timedelta(seconds=0.25))
    await agent.run_one(env.pool, (await agent.fetch_due(env.pool))[0])
    async with env.pool.acquire() as c:
        row = await api.get_booking(bid, c)
        assert row["state"] == "sent" and row["chat_id"] is None
        assert row["destination_name"] == "Grupo" and row["destination_id"] == "-17"


@pytest.mark.parametrize("size", [0, 1, 49, 50, 51, 101])
async def test_session_pages(env, size):
    day = now().date()
    async with env.pool.acquire() as c:
        await c.execute(
            """INSERT INTO telegram_accounts(telegram_id,name,phone,session_enc)
            SELECT i,'Pessoa '||i,'+5511'||i,'private-token' FROM generate_series(1,$1::int) i""",
            size,
        )
        bids = [await make(env, now() + timedelta(hours=i)) for i in (1, 2, 3)]
        seen = []
        for offset in range(0, size + 3, 50):
            data = await api.panel(
                day, day + timedelta(days=1), status="sessions", offset=offset, c=c
            )
            assert data["has_more"] == (size + 3 > offset + 50)
            assert "private-token" not in str(data)
            seen.extend(r["id"] for r in data["rows"])
        assert len(seen) == len(set(seen)) == size + 3 and seen[-3:] == bids
        picked = await api.panel(day, day + timedelta(days=1), status="configured", c=c)
        assert [r["id"] for r in picked["rows"]] == bids


async def test_session_removal_isolated(env):
    a, b = [await make(env, now() + timedelta(hours=i)) for i in (1, 2)]
    async with env.pool.acquire() as c:
        await c.execute("UPDATE bookings SET session_phone='+5511999991122'")
        await c.execute("""INSERT INTO telegram_accounts(telegram_id,name,phone,session_enc)
            VALUES(1,'Titular','+5511999991122','private-token')""")
        await api.revoke_session(a, c)
        assert await c.fetchval(
            "SELECT state='ready' AND paid IS NOT NULL AND session_enc IS NULL FROM bookings WHERE id=$1",
            a,
        )
        assert await c.fetchval(
            "SELECT state='linked' AND session_enc IS NOT NULL FROM bookings WHERE id=$1",
            b,
        )
        assert await c.fetchval("SELECT session_enc IS NOT NULL FROM telegram_accounts")
