"""Agente de envio programado (worker).

Roda continuamente (Background Worker no Render ou serviço Docker).
- Carrega sessões cifradas do banco (delivery=managed).
- Pré-conecta alguns minutos antes do horário.
- Aguarda o gatilho (clock / ok / closed).
- Envia a mensagem uma única vez.
- Apaga sessões temporárias de clientes após conclusão; mantém as pessoais.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import sys
import time
from pathlib import Path
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import asyncpg
from telethon import TelegramClient, errors, events, types, utils, functions


from .domain import BRT, GRACE, WINDOW, matches, now
from . import delivery, preflight
from .telelogin import decrypt_session, telegram_client

POLL = min(3.0, max(0.25, float(os.getenv("WORKER_POLL", "0.5"))))
PRECONNECT = timedelta(minutes=int(os.getenv("PRECONNECT_MINUTES", "4")))
MAX_CONCURRENT = max(1, int(os.getenv("WORKER_MAX", "40")))
PERSONAL_MAX = min(MAX_CONCURRENT, 4)


async def get_pool() -> asyncpg.Pool:
    return await asyncpg.create_pool(
        os.environ["DATABASE_URL"],
        min_size=4,
        max_size=8,
        command_timeout=20,
        # Conexões ociosas nunca são fechadas: o claim no instante do gatilho
        # sempre encontra conexão pronta, sem handshake TCP/TLS no caminho crítico.
        max_inactive_connection_lifetime=0,
        server_settings={"timezone": "UTC"},
    )


async def clear_session(pool: asyncpg.Pool, bid: UUID) -> None:
    async with pool.acquire() as c:
        await c.execute(
            """UPDATE bookings SET session_enc=null, session_phone=null, session_at=null,
               chat_id=null, access_hash=null, agent_hash=null
             WHERE id=$1""",
            bid,
        )


async def report(
    pool: asyncpg.Pool,
    bid: UUID,
    outcome: str,
    reason: str | None = None,
    revision: str | None = None,
    metrics: dict | None = None,
) -> None:
    async with pool.acquire() as c:
        async with c.transaction():
            row = await c.fetchrow(
                """UPDATE bookings SET state=$2, reason=$3, finished=now(),
                   session_enc=null, session_phone=null, session_at=null,
                   chat_id=null, access_hash=null, agent_hash=null
                 WHERE id=$1 AND (($4::text IS NULL AND state IN ('linked','sending')) OR (state='linked' AND xmin::text=$4))
                 RETURNING id""",
                bid,
                outcome,
                reason,
                revision,
            )
            if row:
                m = metrics or {}
                # Trace lives off the bookings row (xmin guard) and is written after
                # the send, never on the critical dispatch path.
                await c.execute(
                    """INSERT INTO booking_preparation(booking,triggered_at,attempted_at,confirmed_at,dispatch_ms,telegram_ms)
                       VALUES($1,$2,$3,$4,$5,$6)
                       ON CONFLICT (booking) DO UPDATE SET
                         triggered_at=excluded.triggered_at,attempted_at=excluded.attempted_at,
                         confirmed_at=excluded.confirmed_at,dispatch_ms=excluded.dispatch_ms,
                         telegram_ms=excluded.telegram_ms""",
                    bid,
                    m.get("triggered_at"),
                    m.get("attempted_at"),
                    m.get("confirmed_at"),
                    m.get("dispatch_ms"),
                    m.get("telegram_ms"),
                )
                await c.execute(
                    "INSERT INTO events(booking, action) VALUES ($1, $2)",
                    bid,
                    f"result_{outcome}" + (f":{reason}" if reason else ""),
                )


async def claim(pool: asyncpg.Pool, bid: UUID, revision: str | None = None) -> bool:
    async with pool.acquire() as c:
        row = await c.fetchrow(
            """UPDATE bookings SET state='sending', claimed=now()
             WHERE id=$1 AND state='linked' AND session_enc IS NOT NULL
               AND paid IS NOT NULL AND consent IS NOT NULL AND chat_id IS NOT NULL
               AND ($2::text IS NULL OR xmin::text=$2)
             RETURNING id""",
            bid,
            revision,
        )
        return bool(row)


def resolve_target(rule: dict) -> Any:
    raw, kind = utils.resolve_id(rule["chat_id"])
    if kind is types.PeerChannel and rule.get("access_hash") is not None:
        return types.InputPeerChannel(raw, rule["access_hash"])
    if kind is types.PeerChat:
        return types.InputPeerChat(raw)
    raise ValueError("Somente grupos são suportados.")


def opened(rights) -> bool:
    """Retorna True se membros comuns podem enviar mensagens.

    Aceita:
    - ChatBannedRights (True = proibido) → UpdateChatDefaultBannedRights
    - ParticipantPermissions (True = permitido) → client.get_permissions
    """
    if rights is None:
        return False
    if isinstance(rights, types.ChatBannedRights):
        banned = bool(
            getattr(rights, "send_messages", False)
            or getattr(rights, "send_plain", False)
        )
        return not banned
    if getattr(rights, "is_banned", False):
        return False
    send = getattr(rights, "send_messages", None)
    if send is None:
        send = getattr(rights, "send_plain", None)
    if send is None:
        return False
    return bool(send)


class Opening:
    def __init__(self, at: datetime):
        self.at = at
        self.version = 0
        self.before: bool | None = None
        self.signal = asyncio.Event()

    def observe(self, is_open: bool, when: datetime, explicit: bool = False) -> None:
        self.version += 1
        if (
            is_open
            and when >= self.at
            and (self.before is False or (self.before is None and explicit))
        ):
            self.signal.set()
        if not is_open:
            self.signal.clear()
        self.before = is_open


def _message_has_media(message) -> bool:
    """Only Telegram-native photos and stickers are authorization signals."""
    return bool(getattr(message, "sticker", None) or getattr(message, "photo", None))


async def wait_clock(when: datetime) -> None:
    """Wait against the event loop's monotonic timer; recheck wall time for drift.

    Nos últimos 50 ms um giro cooperativo (sleep(0)) substitui o timer do SO,
    derrubando o atraso típico de 1-15 ms para menos de 1 ms sem bloquear o loop.
    """
    while True:
        remaining = (when - now()).total_seconds()
        if remaining <= 0:
            return
        if remaining > 0.05:
            await asyncio.sleep(remaining - 0.05)
        else:
            await asyncio.sleep(0)


async def default_rights(client, target):
    """Read default group permissions with one RPC, without extra entity lookup."""
    if isinstance(target, types.InputPeerChannel):
        request = functions.channels.GetChannelsRequest(
            [types.InputChannel(target.channel_id, target.access_hash)]
        )
        expected_id = target.channel_id
    elif isinstance(target, types.InputPeerChat):
        request = functions.messages.GetChatsRequest([target.chat_id])
        expected_id = target.chat_id
    else:
        raise ValueError("Grupo inválido.")
    async with asyncio.timeout(12):
        response = await client(request)
    for chat in response.chats:
        if chat.id == expected_id and isinstance(chat, (types.Chat, types.Channel)):
            return chat.default_banned_rights
    raise ValueError("Grupo indisponível.")


async def wait_trigger(client: TelegramClient, target, rule: dict, ready=None) -> None:
    """Aguarda o gatilho da modalidade configurada.

    - clock (Aberto sem OK): horário exato programado
    - ok (Aberto com OK): autorização da guia (texto exato, figurinha ou imagem)
      somente a partir do horário programado
    - closed (Fechado): primeira reabertura da permissão de envio a partir do horário
      (ignora abertura inicial para rascunhos)
    """
    when = rule["scheduled"]
    mode = rule["mode"]
    if mode == "clock":
        if ready:
            await ready()
        await wait_clock(when)
        return
    if mode == "ok":
        ok = asyncio.Event()

        @client.on(events.NewMessage(chats=target, incoming=True))
        async def on_text(event):
            if event.message.fwd_from:
                return
            media = _message_has_media(event.message)
            # Captions of unrelated attachments must not match an OK either.
            if not media and (
                getattr(event.message, "document", None)
                or getattr(event.message, "media", None)
            ):
                return
            if matches(
                rule,
                event.chat_id,
                event.sender_id,
                event.raw_text,
                event.date,
                has_media=media,
            ):
                ok.set()

        if ready:
            await ready()
        await ok.wait()
        return

    # closed: aguarda reabertura (não a abertura inicial para rascunhos)
    door = rule.get("_door") or Opening(when)

    @client.on(events.Raw(types.UpdateChatDefaultBannedRights))
    async def on_rights(update):
        if utils.get_peer_id(update.peer) == rule["chat_id"]:
            door.observe(opened(update.default_banned_rights), now(), True)

    # Também escuta atualizações de canal (supergrupos usam Channel, não Chat)
    @client.on(events.Raw(types.UpdateChannel))
    async def on_channel(update):
        # Ignore unrelated channel updates. UpdateChannel alone isn't permission proof.
        if (
            not isinstance(target, types.InputPeerChannel)
            or update.channel_id != target.channel_id
        ):
            return
        try:
            before = door.version
            rights = await default_rights(client, target)
            if before == door.version:
                door.observe(rights is None or opened(rights), now())
        except Exception:
            pass

    # Register event handlers first, establish the baseline immediately, then wait.
    before = door.version
    rights = await default_rights(client, target)
    if before == door.version:
        door.observe(rights is None or opened(rights), now())
    if ready:
        await ready()
    while not door.signal.is_set():
        # Event-driven first; bounded fallback if Telegram doesn't emit an update.
        delay = (when - now()).total_seconds()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(
                door.signal.wait(), min(delay, 30) if delay > 0 else 5
            )
        if not door.signal.is_set():
            before = door.version
            rights = await default_rights(client, target)
            if before == door.version:
                door.observe(rights is None or opened(rights), now())


TRANSIENT = (OSError, errors.ServerError, errors.TimedOutError, errors.RpcCallFailError)


def classify_check(exc):
    if isinstance(exc, errors.FloodWaitError):
        return "limit", exc.seconds
    if isinstance(exc, errors.UnauthorizedError):
        return "session", 0
    if isinstance(exc, TRANSIENT):
        return "network", 0
    if isinstance(exc, (ValueError, KeyError, RuntimeError)):
        return "config", 0
    return "error", 0


async def run_one(
    pool: asyncpg.Pool,
    rule: dict,
    claim_fn=claim,
    report_fn=report,
    ready_fn=None,
    metrics=None,
) -> None:
    bid = rule["id"]
    deadline = rule["scheduled"] + (GRACE if rule["mode"] == "clock" else WINDOW)
    client: TelegramClient | None = None
    claimed = False
    snapshot = None
    # Bind the prebuilt Telegram request to the exact PostgreSQL row version.
    # An edit invalidates that version before an old task can claim or fail it.
    if "revision" in rule and claim_fn is claim and report_fn is report:

        async def claim_fn(pool, bid):
            return await claim(pool, bid, rule["revision"])

        async def report_fn(pool, bid, outcome, reason=None):
            await report(
                pool, bid, outcome, reason, None if claimed else rule["revision"], metrics
            )

    metrics = metrics if metrics is not None else {}
    try:
        try:
            raw = decrypt_session(rule["session_enc"])
        except (ValueError, KeyError, RuntimeError):
            await report_fn(pool, bid, "failed", "session_config")
            return
        if now() >= deadline:
            await report_fn(pool, bid, "failed", "late")
            return
        target = resolve_target(rule)
        request = functions.messages.SendMessageRequest(
            peer=target, message=rule["body"], no_webpage=True
        )
        if rule["mode"] == "closed":
            # Keep the last confirmed closed state across reconnects of this task only.
            rule = dict(rule, _door=Opening(rule["scheduled"]))

        async def remember_group(title):
            # Never block the listener or an in-flight send on display data.
            try:
                async with asyncio.timeout(3):
                    await delivery.save_destination(pool, bid, rule["chat_id"], title)
            except Exception as exc:
                print(f"Grupo não atualizado {bid}: {type(exc).__name__}", flush=True)

        async def prepare(conn):
            nonlocal snapshot
            await conn.connect()
            if not await conn.get_me():
                return "session"
            entity = await conn.get_entity(target)
            if not (
                isinstance(entity, types.Chat)
                or (
                    isinstance(entity, types.Channel)
                    and entity.megagroup
                    and not entity.broadcast
                )
            ):
                return "permission"
            if (
                getattr(entity, "left", False)
                or utils.get_peer_id(entity) != rule["chat_id"]
            ):
                return "permission"
            if rule.get("missing_destination") and snapshot is None and entity.title:
                snapshot = asyncio.create_task(remember_group(entity.title))
            return None

        async def mark_ready():
            metrics["prepared_at"] = now()
            if ready_fn:
                await ready_fn()
            print(
                f"FLASH preparado {bid} modo={rule['mode']} horario={rule['scheduled'].isoformat()}",
                flush=True,
            )

        retry_delay = 1
        while True:
            client, problem = await preflight.prepare_with_retry(
                lambda: telegram_client(raw), prepare, deadline, TRANSIENT, bid
            )
            if problem:
                await report_fn(pool, bid, "failed", problem)
                return
            try:
                # Only exhaustion of the waiting window means "no trigger".
                timer = asyncio.timeout(max(0, (deadline - now()).total_seconds()))
                async with timer:
                    await preflight.listen(
                        client, wait_trigger(client, target, rule, ready=mark_ready)
                    )
                    if not client.is_connected():
                        raise ConnectionError("desconectado")
                break
            except TRANSIENT:
                if (
                    timer.expired()
                    and client.is_connected()
                    and metrics.get("prepared_at")
                ):
                    await report_fn(
                        pool,
                        bid,
                        "failed",
                        "late" if rule["mode"] == "clock" else "no_trigger",
                    )
                    return
                if now() >= deadline:
                    raise
                metrics.pop("prepared_at", None)
                if ready_fn:
                    await ready_fn()
                await preflight.close(client)
                client = None
                print(f"FLASH restabelecendo escuta {bid}", flush=True)
                await asyncio.sleep(
                    min(retry_delay, max(0, (deadline - now()).total_seconds() / 3))
                )
                retry_delay = min(15, retry_delay * 2)

        # From here onward the application never replays the request.
        async with asyncio.timeout(min(60, max(0, (deadline - now()).total_seconds()))):
            trigger_ns = time.perf_counter_ns()
            metrics["triggered_at"] = now()
            # Keep the atomic claim: a cancelled or already claimed job must never send.
            if not await claim_fn(pool, bid):
                return
            claimed = True
            if now() >= deadline:
                await report_fn(pool, bid, "failed", "late")
                return
            metrics["attempted_at"] = now()
            attempt_ns = time.perf_counter_ns()
            metrics["dispatch_ms"] = (attempt_ns - trigger_ns) / 1_000_000
            await client(request)
            metrics["telegram_ms"] = (time.perf_counter_ns() - attempt_ns) / 1_000_000
            metrics["confirmed_at"] = now()
        await report_fn(pool, bid, "sent")
        print(
            f"FLASH confirmado {bid} local_ms={metrics['dispatch_ms']:.3f} telegram_ms={metrics['telegram_ms']:.3f}",
            flush=True,
        )
    except asyncio.CancelledError:
        if claimed:
            # Unknown outcome after an interrupted request; never blindly replay.
            with contextlib.suppress(Exception):
                await report_fn(pool, bid, "uncertain", "network")
        raise
    except errors.UnauthorizedError:
        await report_fn(pool, bid, "failed", "session")
    except errors.FloodWaitError:
        await report_fn(pool, bid, "failed", "flood_wait")
    except (errors.ServerError, errors.TimedOutError, errors.RpcCallFailError):
        await report_fn(pool, bid, "uncertain" if claimed else "failed", "network")
    except errors.RPCError as e:
        print(f"Telegram recusou {bid}: {type(e).__name__}", flush=True)
        await report_fn(pool, bid, "failed", "telegram_denied")
    except TimeoutError:
        await report_fn(
            pool,
            bid,
            "uncertain" if claimed else "failed",
            "network",
        )
    except Exception as e:
        print(f"Erro no envio {bid}: {type(e).__name__}", flush=True)
        await report_fn(pool, bid, "uncertain" if claimed else "failed", "network")
    finally:
        if client:
            await preflight.close(client)
        if snapshot is not None:
            await snapshot


async def fetch_due(pool: asyncpg.Pool) -> list[dict]:
    """Busca bookings managed com sessão, próximos do horário."""
    horizon = now() + PRECONNECT + timedelta(minutes=2)
    async with pool.acquire() as c:
        rows = await c.fetch(
            """SELECT id, xmin::text AS revision, scheduled, mode, guide, trigger_text, body,
                      session_enc, chat_id, access_hash, group_name,
                      NOT EXISTS(SELECT 1 FROM booking_destinations d WHERE d.booking=bookings.id
                         AND d.target_id=bookings.chat_id AND d.title IS NOT NULL) AS missing_destination
               FROM bookings
               WHERE delivery = 'managed'
                 AND state = 'linked'
                 AND session_enc IS NOT NULL
                 AND chat_id IS NOT NULL
                 AND paid IS NOT NULL
                 AND consent IS NOT NULL
                 AND scheduled <= $1
                 AND scheduled > now() - interval '30 minutes'
               ORDER BY scheduled
               LIMIT $2""",
            horizon,
            MAX_CONCURRENT,
        )
    out = []
    for r in rows:
        d = dict(r)
        d["scheduled"] = r["scheduled"].astimezone(BRT)
        out.append(d)
    return out


async def personal_due(pool, sweep=True):
    horizon = now() + PRECONNECT + timedelta(minutes=2)
    async with pool.acquire() as c:
        if sweep:
            await delivery.recover_claims(c)
            await delivery.expire_personal(c)
        return await c.fetch(
            """SELECT p.id,p.account_id FROM personal_messages p
            JOIN telegram_accounts a ON a.id=p.account_id
            WHERE p.state='linked' AND p.scheduled<=$1 AND a.session_enc IS NOT NULL
              AND p.scheduled + CASE WHEN p.mode='clock' THEN $2::interval ELSE $3::interval END > now()
            ORDER BY p.scheduled LIMIT 40""",
            horizon,
            GRACE,
            WINDOW,
        )


async def run_personal(pool, mid, aid, worker_id=None):
    async with pool.acquire() as c:
        key = str(aid)
        if not await c.fetchval(
            "SELECT pg_try_advisory_lock(hashtextextended($1::text,78142))", key
        ):
            return
        try:
            row = await c.fetchrow(
                """SELECT p.*,a.session_enc FROM personal_messages p
                JOIN telegram_accounts a ON a.id=p.account_id
                WHERE p.id=$1 AND p.state='linked' AND a.session_enc IS NOT NULL""",
                mid,
            )
            if not row:
                return
            metrics = {}
            print(f"FLASH fila recebida {mid}", flush=True)

            async def personal_ready():
                await c.execute(
                    """UPDATE personal_messages SET prepared_at=$2,prepared_worker=$3
                    WHERE id=$1 AND state='linked'""",
                    mid,
                    metrics.get("prepared_at"),
                    worker_id if metrics.get("prepared_at") else None,
                )

            async def personal_claim(_pool, bid):
                return bool(
                    await c.fetchval(
                        """UPDATE personal_messages SET state='sending',
                    claimed=now(),triggered_at=$2
                    WHERE id=$1 AND state='linked' RETURNING id""",
                        bid,
                        metrics["triggered_at"],
                    )
                )

            async def personal_report(_pool, bid, outcome, reason=None):
                await c.execute(
                    """UPDATE personal_messages SET state=$2,reason=$3,finished=now(),
                    triggered_at=coalesce($4,triggered_at),attempted_at=$5,confirmed_at=$6,
                    dispatch_ms=$7,telegram_ms=$8
                    WHERE id=$1 AND state IN ('linked','sending')""",
                    bid,
                    outcome,
                    reason,
                    metrics.get("triggered_at"),
                    metrics.get("attempted_at"),
                    metrics.get("confirmed_at"),
                    metrics.get("dispatch_ms"),
                    metrics.get("telegram_ms"),
                )
                if outcome != "sent":
                    print(
                        f"FLASH resultado {bid} {outcome} motivo={reason}", flush=True
                    )

            rule = dict(row)
            rule["scheduled"] = row["scheduled"].astimezone(BRT)
            await run_one(
                pool,
                rule,
                claim_fn=personal_claim,
                report_fn=personal_report,
                ready_fn=personal_ready,
                metrics=metrics,
            )
        finally:
            with contextlib.suppress(Exception):
                await c.execute(
                    "SELECT pg_advisory_unlock(hashtextextended($1::text,78142))", key
                )


def error_code(e):
    # Type plus SQLSTATE only -- no DSN, phone, message body or credentials.
    return type(e).__name__ + (
        f" SQLSTATE={e.sqlstate}" if getattr(e, "sqlstate", None) else ""
    )


async def publish(pool, worker_id, status, last_error=None, active=0):
    async with pool.acquire() as c:
        await c.execute(
            """INSERT INTO delivery_worker_status(worker_id,build,status,last_error,active_personal)
            VALUES($1,$2,$3,$4,$5) ON CONFLICT(worker_id) DO UPDATE SET
                heartbeat_at=now(),status=excluded.status,last_error=excluded.last_error,
                active_personal=excluded.active_personal,build=excluded.build""",
            worker_id,
            delivery.BUILD,
            status,
            last_error,
            active,
        )


async def queue_listener(stop, wake):
    """Postgres NOTIFY for instant pickup, periodic polling remains a fallback."""
    while not stop.is_set():
        conn = None
        try:
            conn = await asyncpg.connect(os.environ["DATABASE_URL"], timeout=10)
            await conn.add_listener("agenda_personal_queue", lambda *_: wake.set())
            wake.set()
            print("FLASH notificações PostgreSQL conectadas.", flush=True)
            while not stop.is_set() and not conn.is_closed():
                try:
                    await asyncio.wait_for(stop.wait(), 2)
                except TimeoutError:
                    pass
        except asyncio.CancelledError:
            raise
        except Exception as e:
            print(
                f"FLASH notificações indisponíveis; polling ativo ({error_code(e)}).",
                flush=True,
            )
        finally:
            if conn is not None and not conn.is_closed():
                with contextlib.suppress(Exception):
                    await conn.close()
        if not stop.is_set():
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), 5)


async def worker() -> None:
    if not os.environ.get("TG_API_ID") or not os.environ.get("TG_API_HASH"):
        raise RuntimeError("TG_API_ID e TG_API_HASH são obrigatórios no worker.")
    if not (os.environ.get("SESSION_KEY") or os.environ.get("VAULT_KEY")):
        raise RuntimeError("SESSION_KEY ou VAULT_KEY obrigatória.")

    pool = await get_pool()
    worker_id = uuid4()
    tasks: dict[UUID, asyncio.Task] = {}
    revisions = {}
    personal_tasks: dict[UUID, tuple[UUID, asyncio.Task]] = {}
    stop = asyncio.Event()
    wake = asyncio.Event()
    loop = asyncio.get_running_loop()

    def shutdown():
        stop.set()
        wake.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, shutdown)

    checks = None
    listener = None
    last_heartbeat = -float("inf")
    last_sweep = -float("inf")
    last_booking_poll = -float("inf")
    last_error = None
    try:
        # Either service may deploy first. Run the same idempotent migration with
        # the same DB lock as the Web Service.
        async with pool.acquire() as c, c.transaction():
            await c.execute("SELECT pg_advisory_xact_lock(457009)")
            await c.execute(Path(__file__).with_name("schema.sql").read_text())
        await publish(pool, worker_id, "starting")
        print(
            f"FLASH Worker de envio iniciado. build={delivery.BUILD} polling={POLL}s",
            flush=True,
        )
        listener = asyncio.create_task(queue_listener(stop, wake))
        checks = asyncio.create_task(
            preflight.monitor(
                pool,
                stop,
                PRECONNECT + timedelta(minutes=2),
                lambda token: telegram_client(decrypt_session(token)),
                classify_check,
            )
        )
        print("FLASH precheck ativo: 65 e 15 minutos", flush=True)
        while not stop.is_set():
            wake.clear()
            error = None
            # Clean completed tasks first.
            for bid, t in list(tasks.items()):
                if t.done():
                    if not t.cancelled() and t.exception():
                        print(
                            f"Falha isolada {bid}: {error_code(t.exception())}",
                            flush=True,
                        )
                    tasks.pop(bid, None)
                    revisions.pop(bid, None)
            for mid, (aid, task) in list(personal_tasks.items()):
                if task.done():
                    if not task.cancelled() and task.exception():
                        print(
                            f"FLASH falha na tarefa {mid}: {error_code(task.exception())}",
                            flush=True,
                        )
                    personal_tasks.pop(mid, None)

            # Personal queue is independent of and processed before paid bookings.
            try:
                if personal_tasks:
                    async with pool.acquire() as c:
                        cancelled = await c.fetch(
                            "SELECT id FROM personal_messages WHERE id=ANY($1::uuid[]) AND state='cancelled'",
                            list(personal_tasks),
                        )
                    for row in cancelled:
                        personal_tasks[row["id"]][1].cancel()
                sweep = loop.time() - last_sweep >= 5
                if sweep or len(personal_tasks) < PERSONAL_MAX:
                    due_personal = await personal_due(pool, sweep=sweep)
                    if sweep:
                        last_sweep = loop.time()
                    active_accounts = {x[0] for x in personal_tasks.values()}
                    for row in due_personal:
                        if len(personal_tasks) >= PERSONAL_MAX:
                            break
                        mid, aid = row["id"], row["account_id"]
                        if mid not in personal_tasks and aid not in active_accounts:
                            personal_tasks[mid] = (
                                aid,
                                asyncio.create_task(
                                    run_personal(pool, mid, aid, worker_id)
                                ),
                            )
                            active_accounts.add(aid)
            except Exception as e:
                error = error_code(e)
                if error != last_error:
                    print(f"FLASH erro fila pessoal: {error}", flush=True)

            if (
                loop.time() - last_heartbeat >= delivery.HEARTBEAT_SECONDS
                or error != last_error
            ):
                try:
                    await publish(
                        pool,
                        worker_id,
                        "error" if error else "online",
                        error,
                        len(personal_tasks),
                    )
                    if last_heartbeat == -float("inf") or error != last_error:
                        print(
                            f"FLASH heartbeat {'ERRO' if error else 'ONLINE'}; pessoais={len(personal_tasks)}",
                            flush=True,
                        )
                    last_heartbeat = loop.time()
                except Exception as e:
                    print(f"FLASH erro heartbeat: {error_code(e)}", flush=True)
            last_error = error

            if loop.time() - last_booking_poll >= 1:
                last_booking_poll = loop.time()
                try:
                    if tasks:
                        async with pool.acquire() as c:
                            changed = await c.fetch(
                                """SELECT id,xmin::text AS revision FROM bookings
                                WHERE id=ANY($1::uuid[]) AND state!='sending'""",
                                list(tasks),
                            )
                        for row in changed:
                            bid = row["id"]
                            if row["revision"] != revisions[bid]:
                                old = tasks.pop(bid)
                                revisions.pop(bid, None)
                                old.cancel()
                                await asyncio.gather(old, return_exceptions=True)
                                async with pool.acquire() as c:
                                    await c.execute(
                                        "DELETE FROM booking_preparation WHERE booking=$1",
                                        bid,
                                    )
                    due = await fetch_due(pool) if len(tasks) < MAX_CONCURRENT else []
                    for rule in due:
                        bid = rule["id"]
                        if bid not in tasks and len(tasks) < MAX_CONCURRENT:
                            revisions[bid] = rule["revision"]
                            metrics = {}

                            async def booking_ready(_bid=bid, _m=metrics):
                                async with pool.acquire() as c:
                                    await c.execute(
                                        """INSERT INTO booking_preparation(booking,prepared_at,prepared_worker)
                                           VALUES($1,$2,$3)
                                           ON CONFLICT (booking) DO UPDATE SET
                                             prepared_at=excluded.prepared_at,
                                             prepared_worker=excluded.prepared_worker""",
                                        _bid,
                                        _m.get("prepared_at"),
                                        worker_id if _m.get("prepared_at") else None,
                                    )

                            tasks[bid] = asyncio.create_task(
                                run_one(pool, rule, ready_fn=booking_ready, metrics=metrics)
                            )
                except Exception as e:
                    print(
                        f"Erro ao buscar fila de reservas: {error_code(e)}", flush=True
                    )

            if not stop.is_set():
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(wake.wait(), POLL)
    finally:
        stop.set()
        if listener:
            listener.cancel()
        all_tasks = list(tasks.values()) + [t for _, t in personal_tasks.values()]
        if checks:
            all_tasks.append(checks)
        for t in all_tasks:
            t.cancel()
        await asyncio.gather(
            *all_tasks, *([listener] if listener else []), return_exceptions=True
        )
        with contextlib.suppress(Exception):
            await publish(pool, worker_id, "stopped")
        await pool.close()
        print("FLASH Worker encerrado.", flush=True)


def main() -> None:
    os.umask(0o077)
    try:
        try:
            import uvloop

            asyncio.run(worker(), loop_factory=uvloop.new_event_loop)
        except ImportError:
            asyncio.run(worker())
    except Exception as e:
        sys.exit(
            f"Falha no worker: {error_code(e)}. Verifique DATABASE_URL, TG_API_ID, TG_API_HASH e SESSION_KEY."
        )


if __name__ == "__main__":
    main()
