"""Short Telegram connectivity checks. Never start a login or dispatch a message."""

import asyncio
import contextlib
from datetime import timedelta

from .domain import now

LEAD = timedelta(minutes=65)
SECOND = timedelta(minutes=15)
MARGIN = timedelta(seconds=45)
INTERVAL = 10


def next_check(at, scheduled, status, wait=0):
    if status == "network":
        return at + timedelta(seconds=60)
    if status == "limit":
        return at + timedelta(seconds=max(60, wait + 1))
    if status == "ok" and scheduled - at > SECOND:
        return scheduled - SECOND
    return scheduled


async def close(client):
    with contextlib.suppress(Exception):
        async with asyncio.timeout(5):
            await client.disconnect()


async def probe(factory, encrypted, classify):
    client = None
    try:
        async with asyncio.timeout(18):
            client = factory(encrypted)
            await client.connect()
            # A real authenticated RPC, not the local socket's connected flag.
            return ("ok" if await client.get_me() else "session"), 0
    except Exception as exc:
        return classify(exc)
    finally:
        if client is not None:
            await close(client)


# Only select an encrypted session after obtaining the account lock. No message
# content, phone number or authentication data goes into the diagnostics table.
JOBS = """
SELECT b.id, b.id AS owner, b.scheduled, b.xmin::text AS revision,
       b.session_enc, false AS personal
FROM bookings b
WHERE b.delivery='managed' AND b.state='linked' AND b.paid IS NOT NULL
 AND b.consent IS NOT NULL AND b.chat_id IS NOT NULL AND b.session_enc IS NOT NULL
 AND b.scheduled > now()+$1::interval AND b.scheduled <= now()+$2::interval
UNION ALL
SELECT p.id,p.account_id,p.scheduled,a.xmin::text,a.session_enc,true
FROM personal_messages p JOIN telegram_accounts a ON a.id=p.account_id
WHERE p.state='linked' AND a.session_enc IS NOT NULL
 AND p.scheduled > now()+$1::interval AND p.scheduled <= now()+$2::interval
 AND NOT EXISTS (SELECT 1 FROM personal_messages earlier
                 WHERE earlier.account_id=p.account_id AND earlier.state IN ('linked','sending')
                 AND earlier.scheduled <= now()+$1::interval)
"""
DUE = f""" FROM ({JOBS}) j LEFT JOIN session_checks h
 ON h.job=j.id AND h.revision=j.revision
 WHERE (h.job IS NULL OR h.next_check<=now()) """


async def check_one(pool, item, cutoff, factory, classify):
    async with pool.acquire() as c, c.transaction():
        # Same lock as personal sends and refreshes. One short probe at a time.
        if not await c.fetchval(
            "SELECT pg_try_advisory_xact_lock(hashtextextended($1::text,78142))",
            str(item["owner"]),
        ):
            return
        job = await c.fetchrow(
            "SELECT j.*" + DUE + " AND j.id=$3 AND j.owner=$4",
            cutoff,
            LEAD,
            item["id"],
            item["owner"],
        )
        if not job:
            return
        status, wait = await probe(factory, job["session_enc"], classify)
        at = now()
        await c.execute(
            """INSERT INTO session_checks(job,revision,checked_at,status,next_check)
            VALUES($1,$2,$3,$4,$5) ON CONFLICT(job) DO UPDATE SET
            revision=excluded.revision,checked_at=excluded.checked_at,
            status=excluded.status,next_check=excluded.next_check""",
            job["id"],
            job["revision"],
            at,
            status,
            next_check(at, job["scheduled"], status, wait),
        )
        print(f"FLASH precheck {job['id']} status={status}", flush=True)


async def monitor(pool, stop, preparation, factory, classify):
    cutoff = preparation + MARGIN
    last_cleanup = -float("inf")
    loop = asyncio.get_running_loop()
    while not stop.is_set():
        try:
            if loop.time() - last_cleanup >= 3600:
                await pool.execute(
                    "DELETE FROM session_checks WHERE checked_at<now()-interval '2 days'"
                )
                last_cleanup = loop.time()
            batch = await pool.fetch(
                "SELECT j.id,j.owner" + DUE + " ORDER BY j.scheduled LIMIT 100",
                cutoff,
                LEAD,
            )
            for item in batch:
                if stop.is_set():
                    return
                try:
                    await check_one(pool, item, cutoff, factory, classify)
                except Exception as exc:
                    print(
                        f"FLASH precheck {item['id']} erro={type(exc).__name__}",
                        flush=True,
                    )
        except Exception as exc:
            print(f"FLASH precheck fila erro={type(exc).__name__}", flush=True)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), INTERVAL)


async def prepare_with_retry(factory, prepare, deadline, transient, job):
    """Only retry preparation, never claim or send. Return the live client."""
    delay = 1
    while True:
        remaining = (deadline - now()).total_seconds()
        if remaining <= 0:
            raise ConnectionError("preparation deadline")
        client = factory()
        try:
            async with asyncio.timeout(min(20, remaining)):
                prepared = await prepare(client)
            return client, prepared
        except BaseException as exc:
            await close(client)
            if not isinstance(exc, transient):
                raise
            remaining = (deadline - now()).total_seconds()
            if remaining <= 1:
                raise ConnectionError("network deadline") from exc
            pause = min(delay, remaining / 3)
            print(f"FLASH reconectando {job} em {pause:.1f}s", flush=True)
            await asyncio.sleep(pause)
            delay = min(15, delay * 2)


async def listen(client, trigger):
    """Notice a terminal disconnect even when the event handler waits silently."""
    disconnected = asyncio.shield(client.disconnected)
    task = asyncio.create_task(trigger)
    try:
        done, _ = await asyncio.wait(
            (task, disconnected), return_when=asyncio.FIRST_COMPLETED
        )
        if disconnected in done:
            await disconnected
            raise ConnectionError("telegram disconnected")
        return await task
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        disconnected.cancel()  # Only cancel our shield.
