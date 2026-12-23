"""Shared delivery diagnostics and expiry. No Telegram credentials leave this layer."""

import json

from .domain import GRACE, WINDOW

BUILD = "magnata-4.7"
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
        GRACE,
        WINDOW,
    )
    # A request may have reached Telegram even if the worker died after the claim.
    await c.execute(
        """UPDATE personal_messages SET state='uncertain',reason='network',finished=now()
           WHERE state='sending' AND claimed < now()-interval '90 seconds'"""
    )


async def health(c):
    row = await c.fetchrow(
        """SELECT worker_id,build,heartbeat_at,started_at,status,last_error,active_personal,drafts,
                  heartbeat_at > now()-make_interval(secs=>$1::double precision) AS fresh
           FROM delivery_worker_status
           ORDER BY (status='online' AND heartbeat_at > now()-make_interval(secs=>$1::double precision)) DESC,
                    heartbeat_at DESC LIMIT 1""",
        float(STALE_SECONDS),
    )
    if row is None:
        return {"online": False, "status": "unseen", "expected_build": BUILD}
    data = dict(row)
    data["online"] = bool(
        data["fresh"] and data["status"] == "online" and data["build"] == BUILD
    )
    data["drafts"] = json.loads(data["drafts"]) if data["online"] else {}
    data["expected_build"] = BUILD
    return data


async def recover_claims(c):
    await c.execute("""UPDATE bookings SET state='uncertain',agent_hash=null,finished=now(),reason='network'
      WHERE state='sending' and claimed<now()-interval '90 seconds'""")


async def save_destination(c, bid, chat_id, name):
    # No UPDATE on bookings. The send worker uses its xmin for claim validation.
    return await c.fetchval(
        """
        INSERT INTO booking_destinations(booking,target_id,title)
        SELECT id,chat_id,$3 FROM bookings
        WHERE id=$1 AND chat_id=$2 AND state IN ('linked','sending') AND delivery='managed'
        ON CONFLICT(booking) DO UPDATE SET target_id=excluded.target_id,title=excluded.title
        RETURNING booking""",
        bid,
        chat_id,
        name,
    )
