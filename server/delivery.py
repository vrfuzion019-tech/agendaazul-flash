"""Shared delivery diagnostics and expiry. No Telegram credentials leave this layer."""
from .domain import GRACE, WINDOW

BUILD = "flash-3"
HEARTBEAT_SECONDS = 5
STALE_SECONDS = 20


async def expire_personal(c):
    # Do not replay overdue jobs. If the worker never prepared one, distinguish that
    # from a prepared event-mode job for which no trigger was confirmed.
    await c.execute(
        """UPDATE personal_messages SET state='failed',
           reason=CASE WHEN prepared_at IS NULL THEN 'not_processed'
                       WHEN mode='clock' THEN 'late' ELSE 'no_trigger' END,
           finished=now()
           WHERE state='linked'
           AND scheduled + CASE WHEN mode='clock' THEN $1::interval ELSE $2::interval END <= now()""",
        GRACE, WINDOW,
    )
    # A request may have reached Telegram even if the worker died after the claim.
    await c.execute(
        """UPDATE personal_messages SET state='uncertain',reason='network',finished=now()
           WHERE state='sending' AND claimed < now()-interval '90 seconds'"""
    )


async def health(c):
    row = await c.fetchrow(
        """SELECT worker_id,build,heartbeat_at,started_at,status,last_error,active_personal,
                  heartbeat_at > now()-make_interval(secs=>$1::double precision) AS fresh
           FROM delivery_worker_status
           ORDER BY (status='online' AND heartbeat_at > now()-make_interval(secs=>$1::double precision)) DESC,
                    heartbeat_at DESC LIMIT 1""", float(STALE_SECONDS)
    )
    if row is None:
        return {"online": False, "status": "unseen", "expected_build": BUILD}
    data = dict(row)
    data["online"] = bool(data["fresh"] and data["status"] == "online" and data["build"] == BUILD)
    data["expected_build"] = BUILD
    return data
