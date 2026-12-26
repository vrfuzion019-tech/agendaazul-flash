import asyncio
import json
from datetime import timedelta
from types import SimpleNamespace
import pytest
from server import agent
from server.domain import now
from test_reliability import make, started, Sim

pytest_plugins = ["test_reliability"]


async def test_timing(env, monkeypatch, capsys):
    monkeypatch.setattr(Sim, "session", SimpleNamespace(dc_id=4), raising=False)
    monkeypatch.setenv("FLASH_REGION","lab")
    at = now()+timedelta(seconds=.3)
    await make(env,at,"closed")
    rule=(await agent.fetch_due(env.pool))[0]
    task=asyncio.create_task(agent.run_one(env.pool,rule))
    await started(env,1)
    await agent.wait_clock(at)
    await env.clients[0].change(False)
    await asyncio.wait_for(task,2)
    lines=[json.loads(l.split(" ",1)[1]) for l in capsys.readouterr().out.splitlines() if l.startswith("FLASH_METRIC ")]
    assert len(lines)==1 and env.sent==[17]
    d=lines[0]
    assert d["region"]=="lab" and d["dc"]==4 and d["source"]=="permissoes"
    assert d["opening_read_ms"] is None and d["initial_ms"]>=0
    assert d["reaction_ms"]>=d["db_ms"]>=0
    assert d["observed_ms"]==pytest.approx(d["reaction_ms"]+d["rpc_ms"])
    assert str(rule["id"]) not in str(d) and rule["body"] not in str(d)
    stored = await env.pool.fetchval(
        "SELECT metrics FROM performance_events WHERE origin='managed' AND job=$1",rule["id"]
    )
    assert json.loads(stored) == d and d["latency_ms"] >= 0
