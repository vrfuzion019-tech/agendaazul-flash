import asyncio
import hashlib
import hmac
import os
import secrets
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

import asyncpg
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from . import delivery, identity
from . import telelogin
from .domain import BRT, GRACE, WINDOW, digest, now, price_for, refund_for

ROOT = Path(__file__).resolve().parent
DEMO = os.getenv("DEMO") == "1"
HASH = os.getenv("ADMIN_HASH", "")
COOKIE = "azul_session"


@asynccontextmanager
async def lifespan(app):
    if not DEMO and len(HASH.split(".")) != 2:
        raise RuntimeError("Configure ADMIN_HASH com setup_env.py")
    async with asyncpg.create_pool(
        os.environ["DATABASE_URL"],
        min_size=1,
        max_size=15,
        command_timeout=12,
        server_settings={"timezone": "UTC"},
    ) as pool:
        app.state.db = pool
        async with pool.acquire() as c, c.transaction():
            await c.execute("SELECT pg_advisory_xact_lock(457009)")
            if DEMO and not (await c.fetchval("select current_database()")).endswith(
                "_demo"
            ):
                raise RuntimeError("Use banco separado com sufixo _demo")
            await c.execute((ROOT / "schema.sql").read_text())
            if DEMO:
                from .demo import populate

                await populate(c)
        yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def headers(req: Request, call_next):
    if req.method != "GET" and req.headers.get("X-Azul") != "1":
        return JSONResponse({"detail": "Requisição inválida."}, 403)
    if (
        not req.headers.get("content-length", "0").isdigit()
        or int(req.headers.get("content-length", "0")) > 64000
    ):
        return JSONResponse({"detail": "Dados muito grandes."}, 413)
    res = await call_next(req)
    res.headers["Referrer-Policy"] = "no-referrer"
    res.headers["X-Content-Type-Options"] = "nosniff"
    res.headers["Content-Security-Policy"] = (
        "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'self'; base-uri 'none'; form-action 'self'"
    )
    if req.url.path.startswith("/api"):
        res.headers["Cache-Control"] = "no-store"
    return res


@app.exception_handler(RequestValidationError)
async def invalid(req, exc):
    return JSONResponse(
        {"detail": "Confira os dados obrigatórios, formatos e tamanhos."}, 422
    )


def ensure(ok, message="Operação indisponível para este agendamento.", status=409):
    if not ok:
        raise HTTPException(status, message)


async def db():
    async with app.state.db.acquire() as c:
        yield c


async def admin(req: Request, c=Depends(db)):
    if not DEMO:
        ok = await c.fetchval(
            "SELECT 1 FROM admin_sessions WHERE digest=$1 AND expires>now()",
            digest(req.cookies.get(COOKIE, "")),
        )
        ensure(ok, "Entre novamente para continuar.", 401)
    return c


def verify(password):
    salt, expected = HASH.split(".")
    actual = hashlib.scrypt(
        password.encode(),
        salt=bytes.fromhex(salt),
        n=2**15,
        r=8,
        p=1,
        maxmem=64 * 1024**2,
    ).hex()
    return hmac.compare_digest(expected, actual)


class Login(BaseModel):
    password: str = Field(max_length=256)


@app.post("/api/login")
async def login(data: Login, response: Response, c=Depends(db)):
    ensure(not DEMO)
    async with c.transaction():
        await c.execute("SELECT pg_advisory_xact_lock(457010)")
        await c.execute("delete from attempts where at < now()-interval '1 minute'")
        ensure(
            await c.fetchval("select count(*) from attempts") < 10,
            "Muitas tentativas. Aguarde um minuto.",
            429,
        )
        await c.execute("insert into attempts default values")
    ensure(await asyncio.to_thread(verify, data.password), "Senha incorreta.", 401)
    key = secrets.token_urlsafe(32)
    await c.execute("delete from admin_sessions where expires<=now()")
    await c.execute(
        "insert into admin_sessions values($1,now()+interval '8 hour')", digest(key)
    )
    response.set_cookie(
        COOKIE,
        key,
        max_age=28800,
        httponly=True,
        samesite="strict",
        secure=os.getenv("LOCAL_HTTP") != "1",
    )
    return {"ok": True}


@app.post("/api/logout")
async def logout(req: Request, response: Response, c=Depends(admin)):
    await c.execute(
        "delete from admin_sessions where digest=$1",
        digest(req.cookies.get(COOKIE, "")),
    )
    response.delete_cookie(COOKIE)
    return {"ok": True}


@app.get("/api/health")
async def health(c=Depends(db)):
    return {"ok": await c.fetchval("select true")}


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Customer(Input):
    name: str = Field(min_length=2, max_length=100)
    phone: str = Field(pattern=r"^\+[1-9]\d{7,14}$")


class Booking(Input):
    customer: UUID | None = None
    new: Customer | None = None
    scheduled: datetime
    paid: bool = False
    group_name: str = Field(default="", max_length=100)


class Action(Input):
    action: Literal[
        "pay",
        "link",
        "position",
        "refund",
        "cancel",
        "manual_sent",
        "resolve_sent",
        "resolve_failed",
        "full_refund",
        "edit",
    ]
    position: int | None = Field(default=None, ge=1, le=1000000)
    scheduled: datetime | None = None
    body: str | None = Field(default=None, min_length=1, max_length=1000)
    group_name: str | None = Field(default=None, max_length=100)
    mode: Literal["closed", "ok", "clock"] | None = None
    guide: int | None = Field(default=None, gt=0, lt=2**52)
    trigger_text: str | None = Field(default=None, min_length=1, max_length=96)


async def record(c, booking, action):
    await c.execute("insert into events(booking,action) values($1,$2)", booking, action)


async def add_person(c, person):
    row = await c.fetchrow(
        """INSERT INTO customers(name,phone) VALUES($1,$2)
      ON CONFLICT(phone) DO NOTHING RETURNING id,name,phone""",
        person.name,
        person.phone,
    )
    ensure(row, "Este telefone já está cadastrado. Selecione o cliente existente.")
    return dict(row)


@app.post("/api/customers")
async def create_customer(person: Customer, c=Depends(admin)):
    return await add_person(c, person)


@app.get("/api/customers")
async def customers(q: str = "", offset: int = 0, c=Depends(admin)):
    return [
        dict(r)
        for r in await c.fetch(
            """select c.id,c.name,c.phone,count(b.id) as total,
    max(b.scheduled) as last from customers c left join (
        select id,customer,scheduled from bookings
        union all select id,customer,scheduled from personal_messages
    ) b on b.customer=c.id
    where c.name ilike '%'||$1||'%' or c.phone like '%'||$1||'%'
    group by c.id order by c.name,c.id limit 50 offset $2""",
            q[:100],
            max(0, offset),
        )
    ]


@app.post("/api/bookings")
async def create_booking(data: Booking, c=Depends(admin)):
    requested = now()
    when = data.scheduled
    if when.tzinfo is None:
        when = when.replace(tzinfo=BRT)
    try:
        amount = price_for(requested, when)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    ensure(bool(data.customer) != bool(data.new), "Informe um cliente.", 422)
    key = secrets.token_urlsafe(32) if data.paid else None
    async with c.transaction():
        uid = (await add_person(c, data.new))["id"] if data.new else data.customer
        ensure(
            await c.fetchval("select 1 from customers where id=$1", uid),
            "Cliente inválido.",
            422,
        )
        bid = await c.fetchval(
            """INSERT INTO bookings(customer,created,scheduled,price,paid,state,form_hash,group_name)
        VALUES($1,$2,$3,$4,$5,$6,$7,$8) ON CONFLICT DO NOTHING RETURNING id""",
            uid,
            requested,
            when,
            amount,
            requested if key else None,
            "form" if key else "unpaid",
            digest(key) if key else None,
            data.group_name or None,
        )
        ensure(bid, "Este cliente já tem agendamento neste horário.")
        await record(c, bid, "create")
        if key:
            await record(c, bid, "pay")
    return {"id": bid, "price": amount, "key": key}


FIELDS = """b.id,b.customer,c.name,c.phone,b.scheduled,b.created,b.paid,b.state,b.price,
b.group_name,b.mode,b.delivery,b.identity_at,b.trigger_text,b.guide,b.pulse,b.finished,b.position,b.refund,b.returned,b.reason,
b.session_phone,b.session_at,b.chat_id,b.intake_id,
coalesce(i.group_name,b.group_name) AS requested_group,
d.title AS destination_name,coalesce(b.chat_id,d.target_id)::text AS destination_id,
coalesce(b.state='linked' AND b.pulse>now()-interval '45 seconds',false) as online,
(SELECT h.status FROM session_checks h WHERE h.job=b.id AND h.revision=b.xmin::text) AS check_status,
(SELECT h.checked_at FROM session_checks h WHERE h.job=b.id AND h.revision=b.xmin::text) AS checked_at,
(b.session_enc IS NOT NULL) as has_session"""
JOIN = " FROM bookings b JOIN customers c ON b.customer=c.id "
ADMIN_JOIN = JOIN + """ LEFT JOIN intake_requests i ON i.id=b.intake_id
 LEFT JOIN booking_destinations d ON d.booking=b.id AND b.delivery='managed'
 AND (d.target_id=b.chat_id OR (b.chat_id IS NULL AND b.state IN ('sent','failed','uncertain','cancelled','expired','sending')))
 LEFT JOIN booking_preparation bp ON bp.booking=b.id """


# Match the booking projection without exposing account credentials or inventing financial data.
SAVED_FIELDS = """p.id,p.customer,c.name,c.phone,p.scheduled,p.created,NULL::timestamptz AS paid,
p.state,NULL::int AS price,p.group_name,p.mode,'saved'::text AS delivery,
NULL::timestamptz AS identity_at,p.trigger_text,p.guide,NULL::timestamptz AS pulse,
p.finished,NULL::int AS position,NULL::int AS refund,NULL::timestamptz AS returned,p.reason,
a.phone AS session_phone,NULL::timestamptz AS session_at,p.chat_id,NULL::uuid AS intake_id,
NULL::text AS requested_group,p.group_name AS destination_name,p.chat_id::text AS destination_id,
false AS online,h.status AS check_status,h.checked_at,(a.session_enc IS NOT NULL) AS has_session"""
SAVED_JOIN = """ FROM personal_messages p JOIN telegram_accounts a ON a.id=p.account_id
 JOIN customers c ON c.id=p.customer
 LEFT JOIN session_checks h ON h.job=p.id AND h.revision=a.xmin::text """
SAVED_TIMES = """,p.prepared_at,p.prepared_worker,p.triggered_at,p.attempted_at,p.confirmed_at,
 p.dispatch_ms,p.telegram_ms"""
BOOKING_TIMES = """,bp.prepared_at,bp.prepared_worker,
 bp.triggered_at,bp.attempted_at,bp.confirmed_at,bp.dispatch_ms,bp.telegram_ms"""
SERVICES = """ (SELECT scheduled,state,price,paid,refund,returned FROM bookings
 UNION ALL SELECT scheduled,state,NULL,NULL,NULL,NULL FROM personal_messages) AS services """


@app.get("/api/personal-messages/{mid}")
async def saved_details(mid: UUID, c=Depends(admin)):
    row = await c.fetchrow("SELECT " + SAVED_FIELDS + SAVED_TIMES + ",p.body" + SAVED_JOIN +
                           "WHERE p.id=$1", mid)
    ensure(row, "Agendamento não encontrado.", 404)
    return dict(row)


async def expire(c):
    if DEMO:
        return
    await c.execute(
        """UPDATE bookings SET state='expired',form_hash=null,pair_hash=null,agent_hash=null
      WHERE (state in ('unpaid','form','ready','linked') AND delivery='local' AND scheduled+CASE WHEN mode='clock'
      THEN $1::interval ELSE $2::interval END <= now())""",
        GRACE,
        WINDOW,
    )
    await c.execute("""UPDATE bookings SET state='expired',session_enc=null,session_phone=null,
      session_at=null,chat_id=null,access_hash=null,form_hash=null,pair_hash=null,reason='late'
      WHERE delivery='managed' and state in ('unpaid','form','ready','linked')
      and scheduled+CASE WHEN mode='clock' THEN $1::interval ELSE $2::interval END <= now()""",GRACE,WINDOW)
    await delivery.recover_claims(c)


@app.get("/api/panel")
async def panel(
    start: date,
    end: date,
    q: str = "",
    status: str = "",
    upcoming_first: bool = False,
    offset: int = 0,
    finance: bool = False,
    c=Depends(admin),
):
    ensure(0 <= (end - start).days <= 365, "Escolha um período de até um ano.", 422)
    await expire(c)
    if not DEMO:
        await delivery.expire_personal(c)
    lo = datetime.combine(start, datetime.min.time(), BRT)
    hi = datetime.combine(end + timedelta(days=1), datetime.min.time(), BRT)
    today = now().date()
    if DEMO:
        # Somente a demonstração simula presença e entregas. Não há conexão externa.
        await c.execute("""update bookings set pulse=now() where state='linked' and pulse is not null
        and (agent_hash is null) and pulse<now()-interval '25 seconds'""")
        await c.execute("""update bookings set state='sent',finished=scheduled where state='linked'
          and scheduled<=now() and pulse is not null and agent_hash is null""")
    # Page saved accounts and scheduled sessions together, without sharing authorizations.
    session_view = status in ("sessions", "saved", "configured", "pending", "online", "offline")
    first = max(0, offset)
    saved = []
    if status in ("sessions", "saved"):
        match = """ FROM telegram_accounts a WHERE a.session_enc IS NOT NULL AND
            (a.name ILIKE '%'||$1||'%' OR a.phone ILIKE '%'||$1||'%'
             OR EXISTS (SELECT 1 FROM telegram_groups g WHERE g.account_id=a.id
                  AND (g.name ILIKE '%'||$1||'%' OR g.chat_id::text ILIKE '%'||$1||'%')))"""
        saved = await c.fetch("""SELECT a.id,a.name,a.phone,a.connected_at,'saved' AS source,
            (SELECT count(*) FROM personal_messages p WHERE p.account_id=a.id
             AND p.state IN ('linked','sending')) AS pending""" + match +
            " ORDER BY a.connected_at DESC,a.id LIMIT 51 OFFSET $2", q[:100], first)
        if first:
            first = 0 if saved else max(0, first - await c.fetchval("SELECT count(*)"+match, q[:100]))
    shared = not session_view and not finance
    listing = (
        "select "
        + FIELDS + BOOKING_TIMES
        + ADMIN_JOIN
        + """where b.scheduled>=$1 and b.scheduled<$2
        and (c.name ilike '%'||$3||'%' or c.phone like '%'||$3||'%' or b.group_name ilike '%'||$3||'%' or b.session_phone ilike '%'||$3||'%'
             or i.group_name ilike '%'||$3||'%' or d.title ilike '%'||$3||'%'
             or coalesce(b.chat_id,d.target_id)::text ilike '%'||$3||'%')
        and (case $4::text when 'manual' then b.delivery='manual' and b.state='ready' when 'ready' then b.delivery!='manual' and b.state='ready' when '' then true when 'pending' then (b.delivery!='manual' and b.state in ('ready','form')) or (b.delivery='managed' and b.state='linked' and b.chat_id is null)
        when 'configured' then b.delivery='managed' and b.state='linked' and b.chat_id is not null
        when 'offline' then b.delivery='local' and b.state='linked' and (b.pulse is null or b.pulse<=now()-interval '45 seconds')
        when 'online' then b.delivery='local' and b.state='linked' and b.pulse>now()-interval '45 seconds'
        when 'sessions' then b.delivery!='manual' and b.state in ('form','ready','linked') when 'returned' then b.returned is not null when 'refund' then b.refund>0 and b.returned is null
        when 'paid' then b.paid is not null
        when 'programadas' then b.state='sending' OR (b.state in ('ready','linked') AND b.scheduled+CASE WHEN b.mode='clock' THEN $8::interval ELSE $9::interval END >now())
        else b.state=$4 end)
        """
    )
    if shared:
        listing += " UNION ALL SELECT " + SAVED_FIELDS + SAVED_TIMES + SAVED_JOIN + """
        WHERE p.scheduled >= $1 AND p.scheduled < $2
          AND (c.name ILIKE '%'||$3||'%' OR c.phone LIKE '%'||$3||'%'
               OR a.name ILIKE '%'||$3||'%' OR p.group_name ILIKE '%'||$3||'%'
               OR p.chat_id::text ILIKE '%'||$3||'%' OR p.body ILIKE '%'||$3||'%')
          AND ($4='' OR p.state=$4 OR ($4='programadas' AND p.state IN ('linked','sending')))
        """
    rows = [] if status == "saved" or len(saved) >= 51 else await c.fetch(
        "SELECT * FROM (" + listing + """) AS jobs
         ORDER BY (CASE WHEN $6::boolean THEN scheduled < now() ELSE false END),scheduled,id,delivery
         LIMIT $7 OFFSET $5""",
        lo,hi,q[:100],status,first,upcoming_first,51-len(saved),GRACE,WINDOW,
    )
    upcoming = await c.fetchrow(
        "SELECT * FROM ((SELECT " + FIELDS + ADMIN_JOIN + """
        WHERE b.state='linked' and b.scheduled>=now() AND
        ((b.delivery='local' and b.pulse>now()-interval '45 seconds') or
        (b.delivery='managed' and b.chat_id is not null and b.session_enc is not null))
        ORDER BY b.scheduled,b.id LIMIT 1)
        UNION ALL (SELECT """ + SAVED_FIELDS + SAVED_JOIN + """
        WHERE p.state='linked' AND p.scheduled>=now() AND a.session_enc IS NOT NULL
        ORDER BY p.scheduled,p.id LIMIT 1)) u ORDER BY scheduled,id LIMIT 1"""
    )
    counts = await c.fetchrow("""select (SELECT count(*) FROM telegram_accounts WHERE session_enc IS NOT NULL) as saved,
        count(*) filter(where delivery='local' and state='linked' and pulse>now()-interval '45 seconds') as online,
        count(*) filter(where delivery='local' and state='linked' and (pulse is null or pulse<=now()-interval '45 seconds')) as offline,
        count(*) filter(where delivery='managed' and state='linked' and chat_id is not null) as configured,
        count(*) filter(where (state in ('form','ready') and delivery!='manual') or
        (delivery='managed' and state='linked' and chat_id is null)) as pending from bookings""")
    stats = """count(*) filter(where state!='cancelled') as total,count(*) filter(where state='sent') as sent,
        count(*) filter(where state='unpaid') as waiting,coalesce(sum(price) filter(where paid is not null),0) as revenue,
        coalesce(sum(price) filter(where state='unpaid'),0) as unpaid,
        coalesce(sum(refund) filter(where returned is null),0) as due,
        coalesce(sum(refund) filter(where returned is not null),0) as returned"""
    service_table = " bookings " if finance else SERVICES
    totals = await c.fetchrow(
        "select " + stats + " from " + service_table + " where scheduled>=$1 and scheduled<$2",
        lo,
        hi,
    )
    daily = await c.fetch(
        "select (scheduled at time zone 'America/Sao_Paulo')::date as day,"
        + stats
        + """
        from """ + service_table + " where scheduled>=$1 and scheduled<$2 group by 1 order by 1",
        lo - timedelta(days=8),
        hi + timedelta(days=7),
    )
    return dict(
        rows=[dict(r) for r in [*saved, *rows][:50]],
        has_more=len(saved)+len(rows)>50,
        intake_pending=await c.fetchval("SELECT count(*) FROM intake_requests WHERE status='pending'"),
        upcoming=dict(upcoming) if upcoming else None,
        counts=dict(counts),
        totals=dict(totals),
        daily=[dict(r) for r in daily],
        today=today,
        now=now(),
        demo=DEMO,
        package=bool(DEMO and os.getenv("DEMO_PACKAGE")),
    )


@app.get("/api/bookings/{bid}")
async def get_booking(bid: UUID, c=Depends(admin)):
    r = await c.fetchrow(
        "select "
        + FIELDS
        + BOOKING_TIMES
        + ",b.body,b.consent,b.claimed,b.visitor_name,b.whatsapp,b.unit_name"
        + ",b.detected_position,b.position_checked_at,b.sent_message_id"
        + ADMIN_JOIN
        + "where b.id=$1",
        bid,
    )
    ensure(r, "Agendamento não encontrado.", 404)
    return dict(
        r,
        simulated=DEMO,
        history=[
            dict(x)
            for x in await c.fetch(
                "select action,at from events where booking=$1 order by id", bid
            )
        ],
    )


@app.post("/api/bookings/{bid}")
async def update(bid: UUID, data: Action, c=Depends(admin)):
    key = None
    async with c.transaction():
        r = await c.fetchrow("select * from bookings where id=$1 for update", bid)
        ensure(r, "Agendamento não encontrado.", 404)
        state = r["state"]
        op = data.action
        if op in ("pay", "link"):
            ensure(
                state in (("unpaid",) if op == "pay" else ("form", "ready"))
                and r["scheduled"] > now()
            )
            if r["intake_id"] is not None:
                ensure(op == "pay", "O formulário público já foi recebido; não é necessário um novo cadastro.")
                ensure(r["consent"] and r["body"] and r["mode"], "Dados da solicitação incompletos.")
                await c.execute("""UPDATE bookings SET paid=now(),state='ready',delivery='managed'
                    WHERE id=$1""",bid)
            else:
                key = secrets.token_urlsafe(32)
                await c.execute(
                    """update bookings set paid=coalesce(paid,now()),state='form',
                    form_hash=$2,pair_hash=null,consent=null,body=null,visitor_name=null,whatsapp=null,unit_name=null,identity_at=null,delivery='local',trigger_text=null,guide=null,mode=null where id=$1""",
                    bid,
                    digest(key),
                )
        elif op == "cancel":
            ensure(state in ("unpaid", "form", "ready", "linked"))
            await c.execute(
                """update bookings set state='cancelled',agent_hash=null,form_hash=null,pair_hash=null,session_enc=null,session_phone=null,session_at=null,chat_id=null,access_hash=null
                where id=$1""",
                bid,
            )
        elif op == "manual_sent":
            ensure(
                state == "ready"
                and r["delivery"] == "manual"
                and r["consent"]
                and r["scheduled"] <= now(),
                "Confira no grupo após o horário marcado.",
            )
            await c.execute(
                "update bookings set state='sent',finished=now() where id=$1", bid
            )
        elif op == "position":
            ensure(state == "sent" and data.position and not r["returned"])
            await c.execute(
                "update bookings set position=$2,refund=$3 where id=$1",
                bid,
                data.position,
                refund_for(r["price"], data.position),
            )
        elif op == "full_refund":
            ensure(
                state in ("cancelled", "failed", "expired")
                and r["paid"]
                and not r["returned"]
            )
            await c.execute("update bookings set refund=price where id=$1", bid)
        elif op == "refund":
            ensure(r["refund"] > 0 and not r["returned"])
            await c.execute("update bookings set returned=now() where id=$1", bid)
        elif op in ("resolve_sent", "resolve_failed"):
            ensure(state == "uncertain")
            await c.execute(
                """UPDATE bookings SET state=$2,finished=now(),agent_hash=null WHERE id=$1""", bid, op[8:]
            )
        elif op == "edit":
            # Edição de horário / mensagem / gatilho enquanto ainda não enviou
            ensure(
                state in ("unpaid", "form", "ready", "linked"),
                "Só é possível editar agendamentos que ainda não foram enviados.",
            )
            sets = []
            args = [bid]
            idx = 2
            if data.scheduled is not None:
                when = data.scheduled
                if when.tzinfo is None:
                    when = when.replace(tzinfo=BRT)
                ensure(when > now(), "Selecione um horário futuro em Brasília.")
                # Recalcula preço se o dia mudar e ainda não estiver pago
                if not r["paid"]:
                    try:
                        amount = price_for(now(), when)
                    except ValueError as exc:
                        raise HTTPException(422, str(exc))
                    sets.append(f"price=${idx}")
                    args.append(amount)
                    idx += 1
                sets.append(f"scheduled=${idx}")
                args.append(when)
                idx += 1
            if data.body is not None:
                ensure(
                    state in ("ready", "linked") or r["consent"],
                    "Mensagem só pode ser editada após o cadastro do cliente.",
                )
                sets.append(f"body=${idx}")
                args.append(data.body)
                idx += 1
            if data.group_name is not None:
                ensure(r["chat_id"] is None, "O grupo já está vinculado. Selecione o destino pela conta.")
                sets.append(f"group_name=${idx}")
                args.append(data.group_name.strip() or r["group_name"])
                idx += 1
            if data.mode is not None:
                ensure(
                    state in ("ready", "linked") or r["consent"],
                    "Tipo de envio só pode ser alterado após o cadastro.",
                )
                sets.append(f"mode=${idx}")
                args.append(data.mode)
                idx += 1
                if data.mode != "ok":
                    sets.append("guide=null")
                    sets.append("trigger_text=null")
            effective_mode=data.mode or r["mode"]
            if effective_mode=="ok" and r["delivery"]!="manual" and r["consent"]:
                ensure(data.guide or r["guide"],"Informe o ID da guia.",422)
            if data.guide is not None or data.trigger_text is not None:
                ensure(effective_mode=="ok","Escolha a modalidade Aberto com OK.",422)
            if data.guide is not None:
                sets.append(f"guide=${idx}")
                args.append(data.guide)
                idx += 1
            if data.trigger_text is not None:
                sets.append(f"trigger_text=${idx}")
                args.append(data.trigger_text)
                idx += 1
            ensure(sets, "Nenhum campo para atualizar.", 422)
            try:
                await c.execute(f"UPDATE bookings SET {', '.join(sets)} WHERE id=$1", *args)
            except asyncpg.UniqueViolationError:
                raise HTTPException(409,"Este cliente já tem agendamento nesse horário.")
        if op in ("cancel", "pay", "link"):
            await c.execute("delete from visit_login where booking=$1", bid)
        await record(c, bid, op if op != "edit" else "edit")
    return dict(id=bid, key=key)


Token = Annotated[
    str, StringConstraints(min_length=40, max_length=60, pattern=r"^[A-Za-z0-9_-]+$")
]


class Access(Input):
    key: Token


class Form(Access):
    visitor_name: str = Field(min_length=2, max_length=100)
    whatsapp: str = Field(pattern=r"^\+[1-9][0-9]{7,14}$")
    unit_name: str = Field(min_length=2, max_length=100)
    delivery: Literal["local", "manual", "managed"] = "managed"
    group_name: str = Field(min_length=2, max_length=100)
    mode: Literal["closed", "clock", "ok"]
    guide: int | None = Field(None, gt=0, lt=2**52)
    trigger_text: str | None = Field(None, min_length=1, max_length=96)
    body: str = Field(min_length=1, max_length=1000)
    consent: Literal[True]


@app.post("/api/form/login")
async def login_visit(data: Access, response: Response, c=Depends(db)):
    ensure(not DEMO, "Login desativado na demonstração.", 403)
    return await identity.start(c, digest(data.key), response)


@app.get(identity.CALLBACK)
async def callback(request: Request):
    ensure(not DEMO, "Login desativado na demonstração.", 403)
    return await identity.complete(app.state.db, request)


@app.post("/api/form/info")
async def form_info(data: Access, request: Request, c=Depends(db)):
    link = digest(data.key)
    await identity.pending(c, link)
    if not DEMO and not await identity.verified(c, request, link):
        return {
            "demo": False,
            "identified": False,
            "configured": bool(identity.settings()),
        }
    row = await c.fetchrow(
        """select b.scheduled,b.price,b.group_name,c.name,c.phone,right(c.phone,4) as last"""
        + JOIN
        + """where b.form_hash=$1 and b.state='form' and b.scheduled>now()""",
        link,
    )
    ensure(row, "Link inválido, expirado ou já utilizado.", 404)
    return dict(row, demo=DEMO, identified=not DEMO)


@app.post("/api/form")
async def submit(data: Form, request: Request, response: Response, c=Depends(db)):
    # managed é o modo padrão (sessão no servidor). local permanece para legado.
    delivery = data.delivery or "managed"
    ok = data.mode == "ok" and delivery in ("local", "managed")
    ensure(
        not ok or (data.guide and data.trigger_text),
        "Informe o ID da guia e o gatilho.",
        422,
    )
    link = digest(data.key)
    pair = secrets.token_urlsafe(32) if delivery == "local" and not DEMO else None
    async with c.transaction():
        await identity.pending(c, link)
        ensure(
            DEMO or await identity.verified(c, request, link),
            "Identificação expirada. Entre pelo Telegram novamente.",
            403,
        )
        bid = await c.fetchval(
            """update bookings set form_hash=null,state='ready',group_name=$2,mode=$3,
             guide=$4,trigger_text=$5,body=$6,consent=now(),pair_hash=$7,visitor_name=$8,whatsapp=$9,unit_name=$10,delivery=$11,
             identity_at=coalesce(identity_at,now())
             where form_hash=$1 and state='form' and scheduled>now() and paid is not null returning id""",
            link,
            data.group_name,
            data.mode,
            data.guide if ok else None,
            data.trigger_text if ok else None,
            data.body,
            digest(pair) if pair else None,
            data.visitor_name,
            data.whatsapp,
            data.unit_name,
            delivery,
        )
        ensure(bid, "Link inválido, expirado ou já utilizado.", 404)
        await c.execute("delete from visit_login where booking=$1", bid)
        await record(c, bid, "consent")
    response.delete_cookie(
        identity.PROOF, path="/", secure=True, httponly=True, samesite="strict"
    )
    # Orientação para o cliente falar no WhatsApp do atendimento
    return {
        "pair": pair,
        "demo": DEMO,
        "whatsapp": "+5511976469685",
        "message": "Cadastro concluído. Fale com o atendimento no WhatsApp para efetuar o Pix.",
    }


class Bind(Access):
    agent: Token
    phone: str = Field(pattern=r"^\+[1-9]\d{7,14}$")


class Heartbeat(Input):
    keys: list[Token] = Field(min_length=1, max_length=300)


class Result(Access):
    outcome: Literal["sent", "failed", "uncertain"]
    reason: (
        Literal[
            "telegram_denied",
            "flood_wait",
            "network",
            "session",
            "no_trigger",
            "permission",
            "late",
        ]
        | None
    ) = None


def real():
    ensure(not DEMO, "O ambiente de demonstração não aceita sessões.", 403)


@app.post("/api/agent/prepare", dependencies=[Depends(real)])
async def prepare(data: Access, c=Depends(db)):
    row = await c.fetchrow(
        """select b.id,b.scheduled,b.group_name,b.mode,b.guide,b.trigger_text,b.body,
        right(c.phone,4) as last"""
        + JOIN
        + """where pair_hash=$1 and state='ready' and scheduled>now()
        and scheduled at time zone 'America/Sao_Paulo' >= date_trunc('day',now() at time zone 'America/Sao_Paulo')
        and scheduled at time zone 'America/Sao_Paulo' < date_trunc('day',now() at time zone 'America/Sao_Paulo')+interval '1 day'""",
        digest(data.key),
    )
    ensure(row, "Vínculo indisponível. Use no dia da visita, antes do horário.", 404)
    return dict(row)


@app.post("/api/agent/bind", dependencies=[Depends(real)])
async def bind(data: Bind, c=Depends(db)):
    async with c.transaction():
        bid = await c.fetchval(
            """update bookings b set pair_hash=null,agent_hash=$2,state='linked'
         from customers c where c.id=b.customer and b.pair_hash=$1 and b.state='ready'
         and b.scheduled>now() and c.phone=$3 and b.paid is not null and b.consent is not null
         and (b.scheduled at time zone 'America/Sao_Paulo')::date=(now() at time zone 'America/Sao_Paulo')::date
         returning b.id""",
            digest(data.key),
            digest(data.agent),
            data.phone,
        )
        ensure(bid, "Vínculo inválido. Confira a data e a conta.", 403)
        await record(c, bid, "link_agent")
    return {"ok": True}


@app.post("/api/agent/pulse", dependencies=[Depends(real)])
async def pulse(data: Heartbeat, c=Depends(db)):
    keys = [digest(k) for k in data.keys]
    r = await c.fetch(
        """update bookings set pulse=now() where agent_hash=any($1::text[])
        and state='linked' and scheduled+case when mode='clock' then $2::interval else $3::interval end>now()
        returning agent_hash""",
        keys,
        GRACE,
        WINDOW,
    )
    active = {x["agent_hash"] for x in r}
    return {"live": [i for i, k in enumerate(keys) if k in active]}


@app.post("/api/agent/claim", dependencies=[Depends(real)])
async def claim(data: Access, c=Depends(db)):
    async with c.transaction():
        bid = await c.fetchval(
            """update bookings set state='sending',claimed=now()
         where agent_hash=$1 and state='linked' and paid is not null and consent is not null
         and scheduled<=now() and scheduled+case when mode='clock' then $2::interval else $3::interval end>now()
         returning id""",
            digest(data.key),
            GRACE,
            WINDOW,
        )
        ensure(bid, "Envio indisponível.")
        await record(c, bid, "claim")
    return {"ok": True}


@app.post("/api/agent/result", dependencies=[Depends(real)])
async def result(data: Result, c=Depends(db)):
    async with c.transaction():
        bid = await c.fetchval(
            """update bookings set state=$2,reason=$3,finished=now(),agent_hash=null
        where agent_hash=$1 and (state='sending' or (state='linked' and $2='failed')) returning id""",
            digest(data.key),
            data.outcome,
            data.reason,
        )
        ensure(bid)
        await record(c, bid, data.outcome)
    return {"ok": True}


if DEMO and os.getenv("DEMO_PACKAGE"):

    @app.get("/projeto.zip")
    async def package():
        return FileResponse(
            os.environ["DEMO_PACKAGE"],
            filename="Magnata-Telegramas.zip",
            media_type="application/zip",
        )




# ---------------------------------------------------------------------------
# Login gerenciado de conta Telegram (painel admin)
# ---------------------------------------------------------------------------

class LoginStart(Input):
    phone: str = Field(pattern=r"^\+[1-9]\d{7,14}$")


class LoginCode(Input):
    token: str = Field(min_length=16, max_length=64)
    code: str = Field(min_length=3, max_length=12)


class LoginPassword(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=16, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class LoginCancel(Input):
    token: str = Field(min_length=16, max_length=64)


class SelectGroup(Input):
    chat_id: int = Field(lt=0, gt=-(2**52))
    access_hash: int | None = None
    name: str | None = Field(default=None, max_length=255)


@app.post("/api/bookings/{bid}/login/start")
async def login_start(bid: UUID, data: LoginStart, c=Depends(admin)):
    """Inicia login da conta do cliente (envia código)."""
    ensure(not DEMO, "Login de conta desativado na demonstração.", 403)
    row = await c.fetchrow(
        """SELECT b.id, b.state, b.delivery, b.consent, b.paid, b.intake_id, c.phone
           FROM bookings b JOIN customers c ON c.id = b.customer
           WHERE b.id=$1 FOR UPDATE""",
        bid,
    )
    ensure(row, "Agendamento não encontrado.", 404)
    ensure(row["state"] == "ready", "Já existe um vínculo ou o pedido mudou. Atualize o painel.")
    ensure(row["consent"] and row["paid"], "Formulário e pagamento necessários.")
    ensure(row["delivery"] == "managed", "Este agendamento não usa sessão gerenciada.")

    # Prefer phone from form/customer; allow override
    phone = data.phone or row["phone"]
    ensure(row["intake_id"] is None or phone == row["phone"], "Use o telefone do Telegram informado pela cliente.",422)
    try:
        result = await telelogin.start_login(bid, phone)
    except RuntimeError as e:
        raise HTTPException(400, str(e))
    await record(c, bid, "login_start")
    return result


@app.post("/api/bookings/{bid}/login/code")
async def login_code(bid: UUID, data: LoginCode, c=Depends(admin)):
    ensure(not DEMO, "Login de conta desativado na demonstração.", 403)
    try:
        result = await telelogin.submit_code(data.token, data.code, bid)
    except RuntimeError as e:
        raise HTTPException(400, str(e))

    if result.get("stage") == "done":
        async with c.transaction():
            updated = await c.fetchval(
                """UPDATE bookings SET session_enc=$2, session_phone=$3, session_at=now(),
                       state='linked', agent_hash=null
                 WHERE id=$1 AND state='ready' AND session_enc IS NULL AND paid IS NOT NULL
                   AND consent IS NOT NULL AND delivery='managed' RETURNING id""",
                bid,
                result["session_enc"],
                result["session_phone"],
            )
            ensure(updated, "O agendamento mudou. Confira o vínculo no painel.")
            await record(c, bid, "login_ok")
        # não devolver a sessão ao cliente
        result = {k: v for k, v in result.items() if k != "session_enc"}
        result["message"] = "Login concluído. Agora selecione o grupo de destino."
    return result


@app.post("/api/bookings/{bid}/login/password")
async def login_password(bid: UUID, data: LoginPassword, c=Depends(admin)):
    ensure(not DEMO, "Login de conta desativado na demonstração.", 403)
    try:
        result = await telelogin.submit_password(data.token, data.password, bid)
    except RuntimeError as e:
        raise HTTPException(400, str(e))

    if result.get("stage") == "done":
        async with c.transaction():
            updated = await c.fetchval(
                """UPDATE bookings SET session_enc=$2, session_phone=$3, session_at=now(),
                       state='linked', agent_hash=null
                 WHERE id=$1 AND state='ready' AND session_enc IS NULL AND paid IS NOT NULL
                   AND consent IS NOT NULL AND delivery='managed' RETURNING id""",
                bid,
                result["session_enc"],
                result["session_phone"],
            )
            ensure(updated, "O agendamento mudou. Confira o vínculo no painel.")
            await record(c, bid, "login_ok")
        result = {k: v for k, v in result.items() if k != "session_enc"}
        result["message"] = "Login concluído. Agora selecione o grupo de destino."
    return result


@app.post("/api/bookings/{bid}/login/cancel")
async def login_cancel(bid: UUID, data: LoginCancel, c=Depends(admin)):
    await telelogin.cancel_login(data.token, bid)
    return {"ok": True}


async def verified_groups(c, bid):
    ensure(not DEMO, "Indisponível na demonstração.", 403)
    ensure(await c.fetchval("SELECT pg_try_advisory_xact_lock(hashtextextended($1::text,78142))", str(bid)),
           "A conta está em verificação. Aguarde alguns segundos.")
    row = await c.fetchrow("""SELECT session_enc, chat_id, scheduled, xmin::text AS revision
        FROM bookings WHERE id=$1 AND state='linked' AND delivery='managed'
        AND consent IS NOT NULL AND paid IS NOT NULL""", bid)
    ensure(row and row["session_enc"], "Sessão indisponível. Atualize o agendamento.")
    if row["chat_id"] is not None:
        ensure(row["scheduled"] > now()+timedelta(minutes=int(os.getenv("PRECONNECT_MINUTES","4"))+3),
               "Aguarde o fim da preparação ou do envio.")
    try:
        groups = await asyncio.wait_for(telelogin.list_groups(row["session_enc"]), 25)
    except TimeoutError as exc:
        raise HTTPException(504, "Tempo esgotado ao consultar grupos. Tente novamente.") from exc
    except Exception as exc:
        raise HTTPException(409, "Não foi possível verificar os grupos. Confira a conexão e a autorização.") from exc
    return row, groups


@app.get("/api/bookings/{bid}/groups")
async def booking_groups(bid: UUID, c=Depends(admin)):
    async with c.transaction():
        row, groups = await verified_groups(c, bid)
        return {"groups": [{"id":g["id"], "name":g["name"]} for g in groups],
                "target_present": any(str(row["chat_id"]) == str(g["id"]) for g in groups)}


@app.post("/api/bookings/{bid}/check-destination")
async def check_destination(bid: UUID, c=Depends(admin)):
    async with c.transaction():
        row, groups = await verified_groups(c, bid)
        group = next((g for g in groups if str(g["id"]) == str(row["chat_id"])), None)
        ensure(group, "Grupo vinculado não encontrado. Confira o destino.", 409)
        current = await c.fetchval("SELECT xmin::text FROM bookings WHERE id=$1 FOR UPDATE", bid)
        ensure(current == row["revision"], "O agendamento mudou. Atualize a tela.", 409)
        await delivery.save_destination(c, bid, row["chat_id"], group["name"])
    return {"target_present": True}


@app.post("/api/bookings/{bid}/group")
async def set_group(bid: UUID, data: SelectGroup, c=Depends(admin)):
    async with c.transaction():
        row, groups = await verified_groups(c, bid)
        ensure(row["chat_id"] is None, "Este agendamento já tem um destino confirmado.")
        group = next((g for g in groups if str(g["id"]) == str(data.chat_id)), None)
        ensure(group, "O grupo não está disponível nesta conta. Atualize a lista.", 422)
        access = group.get("access_hash")
        ensure(data.chat_id > -1000000000000 or access is not None, "Atualize a lista do Telegram.", 422)
        changed = await c.fetchval("""UPDATE bookings SET chat_id=$2,access_hash=$3
            WHERE id=$1 AND state='linked' AND chat_id IS NULL AND xmin::text=$4 RETURNING id""",
            bid, data.chat_id, int(access) if access is not None else None,
            row["revision"])
        ensure(changed, "O pedido foi alterado. Reabra o agendamento.")
        await delivery.save_destination(c, bid, data.chat_id, group["name"])
        await record(c, bid, "group_set")
    return {"ok": True}


@app.post("/api/bookings/{bid}/session/revoke")
async def revoke_session(bid: UUID, c=Depends(admin)):
    """Revoga e apaga a sessão imediatamente."""
    async with c.transaction():
        row = await c.fetchrow(
            """UPDATE bookings SET session_enc=null, session_phone=null, session_at=null,
                   chat_id=null, access_hash=null, agent_hash=null, pulse=null, state=CASE WHEN state='linked' THEN 'ready' ELSE state END
             WHERE id=$1 AND (delivery='managed' OR (delivery='local' AND state='linked')) RETURNING id, state""",
            bid,
        )
        ensure(row, "Agendamento não encontrado.", 404)
        if row["state"] == "ready":
            await c.execute("DELETE FROM booking_destinations WHERE booking=$1", bid)
        await record(c, bid, "session_revoked")
    return {"ok": True, "state": row["state"]}


@app.post("/api/bookings/{bid}/position/recheck")
async def recheck_position_route(bid: UUID, c=Depends(admin)):
    """Reconfere a posição da mensagem enviada usando a sessão retida (manual)."""
    row = await c.fetchrow(
        "SELECT state, sent_message_id, session_enc, chat_id FROM bookings WHERE id=$1", bid
    )
    ensure(row, "Agendamento não encontrado.", 404)
    ensure(row["state"] == "sent", "A posição só pode ser conferida após o envio.")
    ensure(row["sent_message_id"] is not None, "O envio ainda não registrou o ID da mensagem.")
    ensure(
        row["session_enc"] is not None and row["chat_id"] is not None,
        "Sessão indisponível para reconferir. Vincule a conta novamente.",
    )
    from .agent import recheck_position

    try:
        position = await recheck_position(app.state.db, bid)
    except Exception:
        raise HTTPException(409, "Não foi possível reconferir a posição agora. Tente novamente em instantes.")
    ensure(position is not None, "Não foi possível contar as mensagens do grupo.")
    await record(c, bid, "position_rechecked")
    return {"ok": True, "position": position}



from . import personal  # noqa: F401 - registra rotas de sessões pessoais
from . import intake  # noqa: F401 - formulário público e conferência administrativa

dist = ROOT.parent / "web" / "dist"
if dist.is_dir():
    @app.get("/solicitar", include_in_schema=False)
    async def public_intake_page():
        return FileResponse(dist / "index.html", headers={"Cache-Control":"no-store"})

    app.mount("/", StaticFiles(directory=dist, html=True))
