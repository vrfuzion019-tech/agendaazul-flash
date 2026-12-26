import asyncio
import json
import time
from datetime import timedelta
from typing import Literal
from uuid import UUID

from fastapi import Depends, Query

from . import api as base
from . import metrics, preflight, telelogin
from .api import admin, app, ensure
from .domain import now

SESSIONS = """
WITH accounts AS (
 SELECT 'saved' origin,a.id,a.name,a.connected_at since FROM telegram_accounts a
 WHERE a.session_enc IS NOT NULL
 UNION ALL SELECT 'managed',b.id,c.name,b.session_at FROM bookings b
 JOIN customers c ON c.id=b.customer WHERE b.delivery='managed' AND b.session_enc IS NOT NULL
)
SELECT a.origin,a.id,a.name,x.* FROM accounts a
LEFT JOIN LATERAL (
 SELECT * FROM (
  SELECT measured_at,dc,latency_ms,status,region,'api' AS via FROM performance_probes
  WHERE origin=a.origin AND owner_id=a.id
  UNION ALL
  (SELECT measured_at,(metrics->>'dc')::int,(metrics->>'latency_ms')::float,'ok',
          metrics->>'region','worker' FROM performance_events
   WHERE origin=a.origin AND owner_id=a.id ORDER BY measured_at DESC LIMIT 1)
 ) samples WHERE a.since IS NULL OR measured_at>=a.since ORDER BY measured_at DESC LIMIT 1
) x ON true ORDER BY lower(a.name),a.id
"""

REPORT = """
WITH jobs AS (
 SELECT b.id,b.customer,c.name,b.scheduled,b.mode,b.state,'managed' AS delivery,
        coalesce(d.title,b.group_name) AS destination,b.position,b.detected_position,
        p.triggered_at,p.attempted_at,p.confirmed_at,p.dispatch_ms,p.telegram_ms
 FROM bookings b JOIN customers c ON c.id=b.customer
 LEFT JOIN booking_preparation p ON p.booking=b.id
 LEFT JOIN booking_destinations d ON d.booking=b.id
 WHERE b.delivery='managed' AND b.scheduled>=$1 AND b.scheduled<$2
 UNION ALL
 SELECT p.id,p.customer,coalesce(c.name,a.name),p.scheduled,p.mode,p.state,'saved',
        p.group_name,NULL::integer,p.detected_position,p.triggered_at,p.attempted_at,
        p.confirmed_at,p.dispatch_ms,p.telegram_ms
 FROM personal_messages p JOIN telegram_accounts a ON a.id=p.account_id
 LEFT JOIN customers c ON c.id=p.customer WHERE p.scheduled>=$1 AND p.scheduled<$2
), history AS (
 SELECT j.*,e.metrics FROM jobs j LEFT JOIN performance_events e
 ON e.origin=j.delivery AND e.job=j.id
 WHERE j.state IN ('sent','failed','uncertain','expired')
 AND ($3='' OR j.mode=$3)
 AND ($4='' OR j.name ILIKE '%'||$4||'%' OR j.destination ILIKE '%'||$4||'%')
), clients AS (
 SELECT DISTINCT ON (coalesce(customer,id)) position,detected_position
 FROM history WHERE state='sent' ORDER BY coalesce(customer,id),scheduled DESC,id DESC
), page AS (
 SELECT * FROM history ORDER BY scheduled DESC,id DESC LIMIT 20 OFFSET $5
)
SELECT count(*) AS total,count(*) FILTER(WHERE state='sent') AS sent,
 count(*) FILTER(WHERE state='uncertain') AS uncertain,
 percentile_cont(.50) WITHIN GROUP(ORDER BY dispatch_ms) FILTER(WHERE state='sent') AS local_ms,
 percentile_cont(.50) WITHIN GROUP(ORDER BY telegram_ms) FILTER(WHERE state='sent') AS rpc_ms,
 percentile_cont(.95) WITHIN GROUP(ORDER BY telegram_ms) FILTER(WHERE state='sent') AS p95,
 count(telegram_ms) FILTER(WHERE state='sent') AS samples,
 (SELECT count(*) FROM clients) AS clients,
 (SELECT count(position) FROM clients) AS verified,
 (SELECT count(*) FROM clients WHERE position BETWEEN 1 AND 25) AS hits,
 (SELECT count(coalesce(position,detected_position)) FROM clients) AS ranked,
 (SELECT count(*) FROM clients WHERE coalesce(position,detected_position) BETWEEN 1 AND 25) AS projected,
 (SELECT json_agg(page ORDER BY scheduled DESC,id DESC) FROM page) AS rows
FROM history
"""


@app.get("/api/performance")
async def performance(days: int = Query(30, ge=1, le=365),
                      mode: Literal["", "closed", "clock", "ok"] = "",
                      q: str = Query("", max_length=100),
                      offset: int = Query(0, ge=0, le=1000000), c=Depends(admin)):
    end = now().replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    report = dict(await c.fetchrow(REPORT, end-timedelta(days=days), end, mode, q.strip(), offset))
    report["rows"] = json.loads(report["rows"] or "[]")
    report["sessions"] = [dict(r) for r in await c.fetch(SESSIONS)]
    report["region"] = metrics.region()
    report["demo"] = base.DEMO
    return report


@app.post("/api/performance/{origin}/{uid}/probe")
async def probe(origin: Literal["saved", "managed"], uid: UUID, c=Depends(admin)):
    ensure(not base.DEMO, "Indisponível na demonstração.", 403)
    async with c.transaction():
        ensure(await c.fetchval("SELECT pg_try_advisory_xact_lock(hashtextextended($1::text,78142))", str(uid)),
               "Sessão ocupada. Aguarde o fim da operação.")
        ensure(not await c.fetchval("""SELECT 1 FROM performance_probes WHERE origin=$1 AND owner_id=$2
            AND measured_at > now()-interval '1 minute'""", origin, uid),
            "Aguarde um minuto entre medições.", 429)
        saved = origin == "saved"
        token = await c.fetchval(
            "SELECT session_enc FROM telegram_accounts WHERE id=$1" if saved else
            "SELECT session_enc FROM bookings WHERE id=$1 AND delivery='managed'", uid)
        ensure(token, "Sessão indisponível.", 404)
        blocked = await c.fetchval(
            """SELECT 1 FROM personal_messages WHERE account_id=$1 AND
               (state='sending' OR (state='linked' AND scheduled<=now()+interval '15 minutes') OR
                (state='sent' AND finished>now()-interval '6 minutes')) LIMIT 1"""
            if saved else
            """SELECT 1 FROM bookings WHERE id=$1 AND
                (state='sending' OR (state='linked' AND scheduled<=now()+interval '15 minutes') OR
                 (state='sent' AND finished>now()-interval '6 minutes'))""", uid)
        ensure(not blocked, "Medição pausada para proteger o envio ou a conferência da posição.")
        client = None
        dc = latency = None
        status = "error"
        try:
            async with asyncio.timeout(10):
                client = telelogin.telegram_client(telelogin.decrypt_session(token))
                await client.connect()
                dc = client.session.dc_id
                start = time.perf_counter_ns()
                me = await client.get_me()
                if me:
                    latency = (time.perf_counter_ns()-start)/1e6
                    status = "ok"
                else:
                    status = "session"
        except (TimeoutError, OSError):
            status = "network"
        except Exception:
            status = "error"
        finally:
            if client:
                await preflight.close(client)
        await c.execute("""INSERT INTO performance_probes(origin,owner_id,dc,latency_ms,status,region)
        VALUES($1,$2,$3,$4,$5,$6) ON CONFLICT(origin,owner_id) DO UPDATE SET measured_at=clock_timestamp(),
        dc=excluded.dc,latency_ms=excluded.latency_ms,status=excluded.status,region=excluded.region""",
        origin,uid,dc,latency,status,metrics.region())
        return {"status":status,"latency_ms":latency,"dc":dc}
