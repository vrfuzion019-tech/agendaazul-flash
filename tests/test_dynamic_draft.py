import asyncio
from datetime import timedelta
from uuid import uuid4

import pytest
from server import agent, delivery
from server.domain import now
from test_reliability import make, started
from test_unified import add

pytest_plugins = ["test_reliability"]


@pytest.mark.parametrize("lead", [300, 142, 59, 3, 0.001])
def test_no_fixed_draft_time(lead):
    when = now()
    door = agent.Opening(when)
    door.pending = object()
    early = when - timedelta(seconds=lead)
    door.observe(True, early)
    assert door.draft is door.pending and door.draft_at == early
    door.observe(True, when, True)
    assert not door.signal.is_set()
    door.observe(False, when)
    assert door.closed_at == when and not door.signal.is_set()
    door.observe(True, when, True)
    assert door.signal.is_set()


async def test_draft_both_queues_and_reopening(env):
    at = now() + timedelta(seconds=.65)
    bid = await make(env, at, "closed")
    mid, aid = await add(env.pool, at)
    wid = uuid4()
    rule = (await agent.fetch_due(env.pool))[0]
    jobs = [asyncio.create_task(agent.run_one(env.pool, rule)),
            asyncio.create_task(agent.run_personal(env.pool, mid, aid, wid))]
    try:
        await started(env,2)
        for c in env.clients:
            await c.change(False)
        await agent.publish(env.pool,wid,"online")
        health = await delivery.health(env.pool)
        assert set(health["drafts"]) == {str(bid),str(mid)}
        assert all(set(x)=={"at","closed"} and not x["closed"] for x in health["drafts"].values())
        await agent.wait_clock(at)
        await asyncio.sleep(.02)
        assert not env.sent
        for c in env.clients:
            await c.change(True)
        await agent.publish(env.pool,wid,"online")
        assert all(x["closed"] for x in (await delivery.health(env.pool))["drafts"].values())
        await env.pool.execute("UPDATE delivery_worker_status SET heartbeat_at=now()-interval '1 minute'")
        assert not (await delivery.health(env.pool))["drafts"]
        await env.clients[0].change(False)
        await asyncio.wait_for(asyncio.gather(*jobs),2)
        assert env.sent == [17,17] and not agent.draft_snapshot()
    finally:
        for j in jobs:
            j.cancel()
        await asyncio.gather(*jobs,return_exceptions=True)


async def test_edit_invalidates_draft(env):
    at=now()+timedelta(seconds=.4)
    bid=await make(env,at,"closed")
    job=asyncio.create_task(agent.run_one(env.pool,(await agent.fetch_due(env.pool))[0]))
    await started(env,1)
    await env.clients[0].change(False)
    await env.clients[0].change(True)
    await env.pool.execute("UPDATE bookings SET body='editado' WHERE id=$1",bid)
    await agent.wait_clock(at)
    await env.clients[0].change(False)
    await asyncio.wait_for(job,2)
    assert not env.sent and not agent.draft_snapshot()
