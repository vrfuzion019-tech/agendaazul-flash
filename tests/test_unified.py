from datetime import timedelta
from pathlib import Path

import pytest
from fastapi import HTTPException

from server import api, personal, agent
from server.domain import now
from test_reliability import make

pytest_plugins = ["test_reliability"]


async def add(c, when, phone="+5511999995400"):
    aid = await c.fetchval(
        """INSERT INTO telegram_accounts(telegram_id,phone,name,session_enc)
        VALUES(99,$1,'Lua','fake-secret') RETURNING id""",
        phone,
    )
    mid = await c.fetchval(
        """INSERT INTO personal_messages(account_id,scheduled,chat_id,group_name,body,mode)
         VALUES($1,$2,-17,'Grupo A','Mensagem salva','closed') RETURNING id""",
        aid,
        when,
    )
    return mid, aid


async def test_mixed_clients(env):
    when = now() + timedelta(minutes=3)
    booking = await make(env, when, "closed")
    async with env.pool.acquire() as c:
        mid, aid = await add(c, when)

        async def panel(**opts):
            return await api.panel(when.date(), when.date(), c=c, **opts)

        for status in ["", "programadas", "linked"]:
            data = await panel(status=status)
            assert {r["id"] for r in data["rows"]} == {mid, booking}
            assert data["totals"]["total"] == 2 and data["totals"]["revenue"] == 6000
            assert data["totals"]["unpaid"] == 0 and data["totals"]["due"] == 0
            assert data["upcoming"]["id"] in (mid, booking)
        assert len((await panel(finance=True))["rows"]) == 1
        assert len((await panel(status="sessions"))["rows"]) == 2
        for q in ["Lua", "999995400", "Grupo A", "Mensagem salva"]:
            assert [r["id"] for r in (await panel(q=q))["rows"]] == [mid]
        details = await api.saved_details(mid, c)
        assert (
            details["destination_name"] == "Grupo A"
            and details["body"] == "Mensagem salva"
        )
        assert "fake-secret" not in str(details) and "access_hash" not in details
        assert len(await api.customers(c=c)) == 2
        assert [r["id"] for r in await agent.fetch_due(env.pool)] == [booking]
        assert [r["id"] for r in await agent.personal_due(env.pool)] == [mid]
        await personal.cancel_message(mid, c)
        with pytest.raises(HTTPException):
            await personal.cancel_message(mid, c)
        assert (await panel(status="cancelled"))["rows"][0]["id"] == mid
        assert (await panel(status="programadas"))["rows"][0]["id"] == booking


async def test_legacy(env):
    when = now() + timedelta(hours=2)
    async with env.pool.acquire() as c:
        await c.execute("DROP TRIGGER personal_customer_link ON personal_messages")
        mid, aid = await add(c, when)
        await c.execute("UPDATE personal_messages SET state='sent'")
        for _ in range(2):
            await c.execute(Path("server/schema.sql").read_text())
        rows = await api.customers(c=c)
        assert len(rows) == 1 and rows[0]["total"] == 1
        assert await c.fetchval("SELECT count(*) FROM bookings") == 0
        assert (await api.saved_details(mid, c))["state"] == "sent"
        assert (await api.panel(when.date(), when.date(), c=c))["totals"]["sent"] == 1


async def test_shared_phone_and_pages(env):
    when = now() + timedelta(hours=1)
    bid = await make(env, when)
    async with env.pool.acquire() as c:
        await c.execute("UPDATE customers SET phone='+5511999995400',name='Nome real'")
        mid, aid = await add(c, when + timedelta(minutes=5))
        await c.execute(
            """INSERT INTO personal_messages(account_id,scheduled,chat_id,group_name,body,mode)
            SELECT $1,$2::timestamptz+i*interval '1 hour',-17,'Grupo A','texto','closed'
            FROM generate_series(1,103) i""",
            aid,
            when,
        )
        rows = await api.customers(c=c)
        assert (
            len(rows) == 1
            and rows[0]["total"] == 105
            and rows[0]["name"] == "Nome real"
        )
        ids = []
        for offset in [0, 50, 100]:
            d = await api.panel(
                when.date(), when.date() + timedelta(days=6), offset=offset, c=c
            )
            ids.extend(r["id"] for r in d["rows"])
            assert d["has_more"] == (offset < 100)
        assert len(set(ids)) == len(ids) == 105 and ids[:2] == [bid, mid]
