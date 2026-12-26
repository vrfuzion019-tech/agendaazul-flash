from types import SimpleNamespace
from datetime import timedelta

import pytest
from fastapi import HTTPException

from server import performance as perf, metrics
from server.domain import now
from test_reliability import make
from test_unified import add

pytest_plugins = ["test_reliability"]


async def test_report(env):
    pool = env.pool
    bid = await make(env, now())
    mid, aid = await add(pool, now())
    await pool.execute("UPDATE bookings SET state='sent',position=26,detected_position=1 WHERE id=$1", bid)
    await pool.execute("""UPDATE personal_messages SET state='sent',detected_position=25,
        dispatch_ms=2,telegram_ms=300 WHERE id=$1""", mid)
    for dc in [4,5]:
        await metrics.store(pool, {"id":mid,"account_id":aid}, {"dc":dc,"latency_ms":123})
    data = await perf.performance(30,"","",0,pool)
    assert data["sent"] == data["clients"] == data["ranked"] == 2
    assert data["verified"] == data["projected"] == 1 and not data["hits"]
    assert data["local_ms"] == 2 and data["p95"] == 300
    assert any(s["dc"] == 4 for s in data["sessions"])
    assert "fake-secret" not in str(data)
    rows = (await perf.performance(30,"closed","grupo",0,pool))["rows"]
    assert len(rows)==1 and rows[0]["metrics"]["dc"]==4
    assert not (await perf.performance(30,"","",20,pool))["rows"]


async def test_measure(env,monkeypatch):
    monkeypatch.setattr(perf.base, "DEMO", False)
    monkeypatch.setattr(perf.telelogin,"decrypt_session",lambda s:s)
    class Client:
        session = SimpleNamespace(dc_id=2)
        async def connect(self): pass
        async def get_me(self): return True
        async def disconnect(self): pass
    monkeypatch.setattr(perf.telelogin,"telegram_client",lambda token:Client())
    bid = await make(env,now())
    async with env.pool.acquire() as c:
        with pytest.raises(HTTPException):
            await perf.probe("managed",bid,c)
        await c.execute("UPDATE bookings SET scheduled=$2 WHERE id=$1",bid,now()+timedelta(hours=1))
        result = await perf.probe("managed",bid,c)
        assert result["dc"]==2 and result["status"]=="ok"
        with pytest.raises(HTTPException) as exc:
            await perf.probe("managed",bid,c)
        assert exc.value.status_code==429
