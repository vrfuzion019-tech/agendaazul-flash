"""Agente de envio programado (worker).

Roda continuamente (Background Worker no Render ou serviço Docker).
- Carrega sessões cifradas do banco (delivery=managed).
- Pré-conecta alguns minutos antes do horário.
- Aguarda o gatilho (clock / ok / closed).
- Envia a mensagem uma única vez.
- A sessão fica salva até revogação.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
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
from . import delivery, preflight, metrics as telemetry
from .telelogin import decrypt_session, telegram_client as make_client


def telegram_client(raw):
    return make_client(raw, request_retries=0)


POLL = min(3.0, max(0.25, float(os.getenv("WORKER_POLL", "0.5"))))
PRECONNECT = timedelta(minutes=int(os.getenv("PRECONNECT_MINUTES", "4")))
MAX_CONCURRENT = max(1, int(os.getenv("WORKER_MAX", "40")))
PERSONAL_MAX = min(MAX_CONCURRENT, 4)
POSITION_DELAY = min(300.0, max(5.0, float(os.getenv("POSITION_DELAY_SECONDS", "8"))))
POSITION_CAP = 5000
# A sessão fica retida após o envio, então a posição pode ser (re)conferida depois.
# A varredura só age depois que o caminho rápido teve sua chance, e recua em falha.
POSITION_RECOVER_MARGIN = 60
POSITION_RETRY_SECONDS = 60
POSITION_MAX_ATTEMPTS = 6
POSITION_SWEEP_SECONDS = 10
POSITION_BATCH = 5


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
    m = metrics or {}
    async with pool.acquire() as c:
        async with c.transaction():
            # A sessão é mantida após o envio; a finalização é exclusivamente manual.
            # O ID da mensagem é gravado já no envio para a posição poder ser recuperada.
            row = await c.fetchrow(
                """UPDATE bookings SET state=$2, reason=$3, finished=now(), agent_hash=null,
                   sent_message_id=coalesce($5::bigint, sent_message_id),queue_anchor=$6
                 WHERE id=$1 AND (($4::text IS NULL AND state IN ('linked','sending')) OR (state='linked' AND xmin::text=$4))
                 RETURNING id""",
                bid,
                outcome,
                reason,
                revision,
                m.get("message_id"), m.get("anchor"),
            )
            if row:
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
        self.job_id = None
        self.pending = None
        self.draft = None
        self.draft_at = None
        self.closed_at = None

    def observe(self, is_open: bool, when: datetime, explicit: bool = False) -> None:
        self.version += 1
        if is_open and when < self.at and self.before is not True:
            # A mensagem já está montada. Fixe a mesma requisição, inclusive random_id.
            # Não use SaveDraft: o rascunho pessoal da conta permanece intacto.
            self.draft = self.pending
            self.draft_at = when
            self.closed_at = None
        elif not is_open and self.draft_at and self.closed_at is None:
            self.closed_at = when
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


_waiting = {}


def _consume_task(task):
    if not task.cancelled():
        task.exception()


def is_closed_hint(rule, event, instant):
    """Sinal auxiliar. Não autentica a guia e não autoriza disparo."""
    if rule["mode"] != "closed" or event.chat_id != rule["chat_id"]:
        return False
    if rule.get("guide") and event.sender_id != rule["guide"]:
        return False
    remaining = (rule["scheduled"] - instant).total_seconds()
    if not 15 <= remaining <= 90 or not event.date:
        return False
    if not -2 <= (instant - event.date).total_seconds() <= 10:
        return False
    msg = event.message
    if getattr(msg,"fwd_from",None) or getattr(event,"out",False):
        return False
    return bool(getattr(msg,"sticker",None)) or (
        not getattr(msg,"media",None) and (event.raw_text or "").strip().casefold()=="ok"
    )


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
        rule.pop("_anchor", None)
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
                if not ok.is_set():
                    rule["_anchor"] = getattr(event.message, "id", None)
                    ok.set()

        if ready:
            await ready()
        await ok.wait()
        return

    # Só compartilha permissões públicas do mesmo grupo e horário neste worker.
    door = rule.get("_door") or Opening(when)
    key = (rule["chat_id"], when)
    rule.pop("_anchor", None)
    door.signal.clear()
    door.received_ns = None
    rule.pop("_initial_ms",None)
    active = True
    channel_reading = False
    channel_dirty = False

    def observe(value, source, explicit=False, read_start=None):
        if not active:
            return
        instant = now()
        door.observe(value, instant, explicit)
        if not value:
            door.received_ns = None
        if door.signal.is_set():
            if door.received_ns is None:
                door.received_ns = time.perf_counter_ns()
                door.read_start = read_start
                door.source = source
            for other in _waiting.get(key, ()):
                if other is not door and other.before is False and not other.signal.is_set():
                    other.observe(True, instant, True)
                    other.source = "mesmo_grupo"
                    other.received_ns = door.received_ns
                    other.read_start = door.read_start

    @client.on(events.Raw(types.UpdateChatDefaultBannedRights))
    async def on_rights(update):
        if active and utils.get_peer_id(update.peer) == rule["chat_id"]:
            observe(opened(update.default_banned_rights), "permissoes", True)

    async def refresh(source):
        if door.signal.is_set():
            return
        version = door.version
        start = time.perf_counter_ns()
        rights = await default_rights(client, target)
        if active and version == door.version:
            if source == "inicial":
                rule["_initial_ms"] = (time.perf_counter_ns()-start)/1e6
            observe(rights is None or opened(rights), source, read_start=start)

    @client.on(events.Raw(types.UpdateChannel))
    async def on_channel(update):
        nonlocal channel_reading, channel_dirty
        if (not active or not isinstance(target, types.InputPeerChannel)
                or update.channel_id != target.channel_id or door.signal.is_set()):
            return
        if channel_reading:
            channel_dirty = True
            return
        channel_reading = True
        try:
            # Só uma releitura adicional por rajada. Nunca envie por um aviso genérico.
            for _ in range(2):
                channel_dirty = False
                await refresh("canal")
                if not active or not channel_dirty or door.signal.is_set():
                    break
        except Exception:
            pass  # A leitura periódica continua independente.
        finally:
            channel_reading = False

    # Uma mensagem pode solicitar uma leitura, mas nunca estabelecer uma abertura.
    # Se a guia não estiver identificada, não atribuir autoria ao aviso.
    hint = asyncio.Event()

    @client.on(events.NewMessage(chats=target, incoming=True))
    async def on_hint(event):
        if active and not hint.is_set() and is_closed_hint(rule, event, now()):
            hint.set()

    async def check_closed(reason):
        version = door.version
        start = time.perf_counter_ns()
        try:
            async with asyncio.timeout(2):
                rights = await default_rights(client, target)
        except Exception as exc:
            print(f"FLASH verificação {reason} {rule.get('id')} erro={type(exc).__name__}", flush=True)
            return
        if not active or now() >= when:
            return
        closed = rights is not None and not opened(rights)
        if version == door.version and closed:
            observe(False, reason)
        elapsed = (time.perf_counter_ns()-start)/1e6
        print(f"FLASH verificação {reason} {rule.get('id')} fechado={closed} consulta_ms={elapsed:.2f}",flush=True)

    async def preparation():
        # Só uma verificação por aviso durante a escuta. A última é independente.
        left = (when - now()).total_seconds()
        if left > 15:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(hint.wait(), left-14)
                if (when-now()).total_seconds() >= 12:
                    await check_closed("aviso")
        left = (when-now()).total_seconds()
        if left > 6:
            await asyncio.sleep(left-6)
        if (when-now()).total_seconds() > 3 and door.before is not False:
            await check_closed("final")

    async def baseline():
        # A última mensagem visível antes da hora é um limite inferior.
        await asyncio.sleep(max(0, (when - now()).total_seconds() - 4))
        if door.before is not False or now() >= when:
            return
        v = door.version
        try:
            async with asyncio.timeout(2):
                last = await client.get_messages(target, limit=1)
            if last and v == door.version and now() < when:
                rule["_anchor"] = last[0].id
        except Exception:
            pass  # A estimativa por horário continua possível.

    async def watchdog():
        first_after = True
        while True:
            remaining = (when - now()).total_seconds()
            delay = min(30, remaining) if remaining > 0 else (1 if remaining > -10 else 5)
            if remaining <= 0 and first_after:
                first_after = False
                # Uma das duas escutas desloca sua consulta, sem aumentar a frequência contínua.
                if remaining > -10 and getattr(door, "half_phase", False):
                    delay = .5
            await asyncio.sleep(delay)
            await refresh("consulta")

    tasks = []
    try:
        await refresh("inicial")
        peers = _waiting.setdefault(key, set())
        door.half_phase = bool(peers) and not any(getattr(d,"half_phase",False) for d in peers)
        peers.add(door)
        if ready:
            await ready()
        watcher = asyncio.create_task(watchdog())
        tasks.extend([watcher, asyncio.create_task(baseline()), asyncio.create_task(preparation())])
        while not door.signal.is_set():
            signal_task = asyncio.create_task(door.signal.wait())
            tasks.append(signal_task)
            await asyncio.wait((signal_task, watcher), return_when=asyncio.FIRST_COMPLETED)
            if watcher.done() and not door.signal.is_set():
                await watcher
        rule["_source"] = getattr(door, "source", "evento")
        rule["_received_ns"] = getattr(door, "received_ns", None)
        rule["_hint"] = hint.is_set()
        rule["_read_start"] = getattr(door,"read_start",None)
    finally:
        active = False
        if key in _waiting:
            _waiting[key].discard(door)
            if not _waiting[key]:
                del _waiting[key]
        for task in tasks:
            task.cancel()
            task.add_done_callback(_consume_task)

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
    position_fn=None,
) -> None:
    bid = rule["id"]
    deadline = rule["scheduled"] + (GRACE if rule["mode"] == "clock" else WINDOW)
    client: TelegramClient | None = None
    claimed = False
    handed_off = False
    message_id = None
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
            door = Opening(rule["scheduled"])
            door.pending = request
            door.job_id = str(bid)
            rule = dict(rule, _door=door)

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
            start_check = time.perf_counter_ns()
            if not await conn.get_me():
                return "session"
            metrics["latency_ms"] = (time.perf_counter_ns()-start_check)/1e6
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

        if rule["mode"] == "closed" and door.draft is not None:
            request = door.draft
            metrics["draft_at"] = door.draft_at
        # From here onward the application never replays the request.
        async with asyncio.timeout(min(60, max(0, (deadline - now()).total_seconds()))):
            trigger_ns = time.perf_counter_ns()
            metrics["triggered_at"] = now()
            # Keep the atomic claim: a cancelled or already claimed job must never send.
            db_start = time.perf_counter_ns()
            if not await claim_fn(pool, bid):
                return
            db_end = time.perf_counter_ns()
            claimed = True
            if now() >= deadline:
                await report_fn(pool, bid, "failed", "late")
                return
            metrics["attempted_at"] = now()
            attempt_ns = time.perf_counter_ns()
            metrics["dispatch_ms"] = (attempt_ns - trigger_ns) / 1_000_000
            result = await client(request)
            response_ns = time.perf_counter_ns()
            # O envio já foi aceito. Metadados incompletos não invalidam o envio.
            with contextlib.suppress(AttributeError, ValueError, TypeError):
                message_id = sent_message_id(result, request)
            metrics["anchor"] = rule.get("_anchor")
            metrics["message_id"] = message_id
            metrics["telegram_ms"] = (time.perf_counter_ns() - attempt_ns) / 1_000_000
            metrics["confirmed_at"] = now()
        if rule.get("_received_ns"):
            reaction = (attempt_ns - rule["_received_ns"])/1e6
            metrics["reaction_ms"] = reaction
        await report_fn(pool, bid, "sent")
        # Diagnóstico após confirmação, sem nova consulta ao Telegram.
        with contextlib.suppress(Exception):
            read_start = rule.get("_read_start")
            received = rule.get("_received_ns")
            data = {
                "build": delivery.BUILD,
                "region": telemetry.region(),
                "latency_ms": metrics.get("latency_ms"),
                "dc": getattr(getattr(client,"session",None),"dc_id",None),
                "group": "super" if isinstance(target, types.InputPeerChannel) else "basic",
                "mode": rule["mode"],
                "source": rule.get("_source",rule["mode"]),
                "initial_ms": rule.get("_initial_ms"),
                "opening_read_ms": (received-read_start)/1e6 if received and read_start else None,
                "db_ms": (db_end-db_start)/1e6,
                "reaction_ms": metrics.get("reaction_ms"),
                "rpc_ms": (response_ns-attempt_ns)/1e6,
                "observed_ms": (response_ns-(read_start or received))/1e6 if received else None,
            }
            print("FLASH_METRIC "+json.dumps(data,separators=(",",":")),flush=True)
            if pool is not None:
                try:
                    async with asyncio.timeout(2):
                        await telemetry.store(pool, rule, data)
                except Exception as exc:
                    print(f"FLASH métricas indisponíveis: {type(exc).__name__}",flush=True)
        if position_fn and message_id is not None:
            # Post-send queue-position analysis reuses this live connection; ownership
            # of the client transfers to the delayed task, which closes it afterwards.
            handed_off = bool(await position_fn(client, rule, message_id, metrics))
        print(
            f"FLASH confirmado {bid} rascunho={metrics.get('draft_at')} aviso={rule.get('_hint', False)} "
            f"abertura_local_ate_envio_ms={metrics.get('reaction_ms', -1):.3f} origem={rule.get('_source', rule['mode'])} local_ms={metrics['dispatch_ms']:.3f} telegram_ms={metrics['telegram_ms']:.3f}",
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
        if client and not handed_off:
            await preflight.close(client)
        if snapshot is not None:
            await snapshot


def sent_message_id(result, request=None) -> int | None:
    if isinstance(result, types.UpdateShortSentMessage):
        return result.id
    updates = getattr(result, "updates", None) or []
    for u in updates:
        if isinstance(u, types.UpdateMessageID) and (
            request is None or u.random_id == request.random_id
        ):
            return u.id
    ids = set()
    for u in updates:
        if not isinstance(u, (types.UpdateNewMessage, types.UpdateNewChannelMessage)):
            continue
        m = u.message
        if request is None or (
            m.out and utils.get_peer_id(m.peer_id) == utils.get_peer_id(request.peer)
            and m.message == request.message
        ):
            ids.add(m.id)
    return ids.pop() if len(ids) == 1 else None


async def count_position(client, target, message_id, start, anchor=None):
    """Conta mensagens visíveis, sem inferir quantidade por diferença de IDs."""
    if anchor is not None and anchor >= message_id:
        return None
    boundary = start.replace(microsecond=0)
    count = 0
    scanned = 0
    previous = message_id + 1
    async for msg in client.iter_messages(target, offset_id=previous, limit=POSITION_CAP + 1):
        scanned += 1
        if msg.id >= previous or (not count and msg.id != message_id):
            return None
        previous = msg.id
        if anchor is not None and msg.id <= anchor:
            break
        if msg.date is None:
            return None
        if msg.date < boundary:
            break
        if isinstance(msg, (types.MessageService, types.MessageEmpty)) or getattr(msg, "action", None):
            if msg.id == message_id:
                return None
            continue
        count += 1
        if count > POSITION_CAP:
            return None
    else:
        # Telethon limita os itens retornados, incluindo eventos de serviço.
        if previous != message_id + 1 and scanned >= POSITION_CAP + 1:
            return None
    return count or None


def queue_table(saved):
    return "personal_messages" if saved else "bookings"


async def record_position(pool, bid, message_id, position, saved=False):
    async with pool.acquire() as c:
        await c.execute(
            f"""UPDATE {queue_table(saved)} SET
                detected_position=coalesce($3,detected_position),
                position_checked_at=now(), position_attempts=position_attempts+1
                WHERE id=$1 AND state='sent' AND sent_message_id=$2""",
            bid, message_id, position or None,
        )


async def note_position_attempt(pool, bid, saved=False):
    async with pool.acquire() as c:
        await c.execute(
            f"""UPDATE {queue_table(saved)} SET position_checked_at=now(), position_attempts=position_attempts+1
               WHERE id=$1 AND state='sent' AND detected_position IS NULL""", bid,
        )


async def check_position(pool, client, rule, message_id, metrics):
    bid = rule["id"]
    try:
        await asyncio.sleep(POSITION_DELAY)
        async with asyncio.timeout(40):
            position = await count_position(client, resolve_target(rule), message_id,
                                            rule["scheduled"], metrics.get("anchor"))
        await record_position(pool, bid, message_id, position)
        print(f"FLASH posição {bid} detectada={position}", flush=True)
    except Exception as exc:
        with contextlib.suppress(Exception):
            await note_position_attempt(pool, bid)
        print(f"FLASH posição {bid} falhou={type(exc).__name__}", flush=True)
    finally:
        await preflight.close(client)


async def recheck_position(pool, bid, saved=False):
    async with pool.acquire() as c:
        if saved:
            row = await c.fetchrow(
                """SELECT p.*,a.session_enc FROM personal_messages p JOIN telegram_accounts a ON a.id=p.account_id
                WHERE p.id=$1 AND p.state='sent' AND p.sent_message_id IS NOT NULL
                AND a.session_enc IS NOT NULL AND NOT EXISTS (
                    SELECT 1 FROM personal_messages n WHERE n.account_id=p.account_id AND
                    (n.state='sending' OR (n.state='linked' AND n.scheduled <= now()+interval '10 minutes'))
                )""", bid)
        else:
            row = await c.fetchrow(
                """SELECT id,session_enc,chat_id,access_hash,scheduled,sent_message_id,queue_anchor
                FROM bookings WHERE id=$1 AND state='sent' AND sent_message_id IS NOT NULL
                AND session_enc IS NOT NULL AND chat_id IS NOT NULL""", bid)
        if not row:
            return None
        key = str(row["account_id"] if saved else bid)
        if not await c.fetchval("SELECT pg_try_advisory_lock(hashtextextended($1::text,78142))", key):
            return None
        try:
            client = telegram_client(decrypt_session(row["session_enc"]))
            try:
                async with asyncio.timeout(40):
                    await client.connect()
                    if not await client.get_me():
                        raise ValueError("Sessão indisponível")
                    position = await count_position(client, resolve_target(dict(row)),
                        row["sent_message_id"], row["scheduled"], row["queue_anchor"])
            finally:
                await preflight.close(client)
        finally:
            await c.execute("SELECT pg_advisory_unlock(hashtextextended($1::text,78142))", key)
    await record_position(pool, bid, row["sent_message_id"], position, saved)
    return position


async def recover_positions(pool, stop) -> None:
    """Varredura: reconecta pela sessão retida para reservas enviadas cuja posição
    não foi detectada (perdida em restart ou falha do caminho rápido)."""
    while not stop.is_set():
        try:
            async with pool.acquire() as c:
                rows = await c.fetch(
                    """SELECT b.id,false AS saved FROM bookings b
                       WHERE b.state='sent' AND b.sent_message_id IS NOT NULL
                         AND b.detected_position IS NULL AND b.session_enc IS NOT NULL
                         AND b.chat_id IS NOT NULL
                         AND b.finished <= now()-make_interval(secs=>$1::double precision)
                         AND b.finished > now()-interval '2 hours'
                         AND (b.position_checked_at IS NULL
                              OR b.position_checked_at <= now()-make_interval(secs=>$2::double precision))
                         AND b.position_attempts < $3
                       UNION ALL SELECT p.id,true AS saved FROM personal_messages p
                       JOIN telegram_accounts a ON a.id=p.account_id
                       WHERE p.state='sent' AND p.sent_message_id IS NOT NULL AND a.session_enc IS NOT NULL
                         AND p.detected_position IS NULL AND p.position_attempts < $3
                         AND p.finished BETWEEN now()-interval '2 hours' AND now()-make_interval(secs=>$5::double precision)
                         AND (p.position_checked_at IS NULL OR p.position_checked_at <= now()-make_interval(secs=>$2::double precision))
                         AND NOT EXISTS (SELECT 1 FROM personal_messages n WHERE n.account_id=p.account_id
                             AND (n.state='sending' OR (n.state='linked' AND n.scheduled<=now()+interval '10 minutes')))
                       LIMIT $4""",
                    float(POSITION_DELAY + POSITION_RECOVER_MARGIN),
                    float(POSITION_RETRY_SECONDS),
                    POSITION_MAX_ATTEMPTS,
                    POSITION_BATCH, float(POSITION_DELAY),
                )
            for row in rows:
                if stop.is_set():
                    return
                try:
                    await recheck_position(pool, row["id"], row["saved"])
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    with contextlib.suppress(Exception):
                        await note_position_attempt(pool, row["id"], row["saved"])
                    print(
                        f"FLASH posição {row['id']} recuperação falhou={type(exc).__name__}",
                        flush=True,
                    )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"FLASH varredura posição erro={type(exc).__name__}", flush=True)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), POSITION_SWEEP_SECONDS)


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
                    dispatch_ms=$7,telegram_ms=$8,sent_message_id=$9,queue_anchor=$10
                    WHERE id=$1 AND state IN ('linked','sending')""",
                    bid,
                    outcome,
                    reason,
                    metrics.get("triggered_at"),
                    metrics.get("attempted_at"),
                    metrics.get("confirmed_at"),
                    metrics.get("dispatch_ms"),
                    metrics.get("telegram_ms"), metrics.get("message_id"), metrics.get("anchor"),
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


def draft_snapshot():
    # Não expor textos, chaves, IDs de grupo ou dados das contas.
    return {
        d.job_id: {"at": d.draft_at.isoformat(), "closed": d.closed_at is not None}
        for peers in _waiting.values() for d in peers
        if d.job_id and d.draft is not None and not d.signal.is_set()
    }


async def publish(pool, worker_id, status, last_error=None, active=0):
    async with pool.acquire() as c:
        await c.execute(
            """INSERT INTO delivery_worker_status(worker_id,build,status,last_error,active_personal,drafts)
            VALUES($1,$2,$3,$4,$5,$6::jsonb) ON CONFLICT(worker_id) DO UPDATE SET
                heartbeat_at=now(),status=excluded.status,last_error=excluded.last_error,
                active_personal=excluded.active_personal,build=excluded.build,drafts=excluded.drafts""",
            worker_id,
            delivery.BUILD,
            status,
            last_error,
            active,
            json.dumps(draft_snapshot() if status == "online" else {}),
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
    position_tasks: set[asyncio.Task] = set()
    stop = asyncio.Event()
    wake = asyncio.Event()
    loop = asyncio.get_running_loop()

    async def position_fn(client, rule, message_id, metrics):
        task = asyncio.create_task(check_position(pool, client, rule, message_id, metrics))
        position_tasks.add(task)
        task.add_done_callback(position_tasks.discard)
        return True

    def shutdown():
        stop.set()
        wake.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, shutdown)

    checks = None
    listener = None
    positions = None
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
        positions = asyncio.create_task(recover_positions(pool, stop))
        print("FLASH recuperação de posição ativa (sessão retida)", flush=True)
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
                                run_one(pool, rule, ready_fn=booking_ready, metrics=metrics,
                                        position_fn=position_fn)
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
        all_tasks = list(tasks.values()) + [t for _, t in personal_tasks.values()] + list(position_tasks)
        if checks:
            all_tasks.append(checks)
        if positions:
            all_tasks.append(positions)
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
