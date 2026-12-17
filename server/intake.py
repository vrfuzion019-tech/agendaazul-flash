"""Public service requests. No authentication codes, sessions or payments accepted here."""
from datetime import date, datetime, time, timedelta
import secrets
from typing import Literal
from uuid import UUID

from fastapi import Depends, HTTPException, Request
from pydantic import Field

from .api import app, admin, db, ensure, Input, record
from . import api as base
from .domain import BRT, digest, now, price_for

MAX_DATES = 14
MAX_DAYS = 90
CHALLENGE_HOURS = 2
MAX_ATTEMPTS = 5


def client_key(request):
    # Do not expose raw addresses in the intake table; use the ASGI peer address.
    host = request.client.host if request.client else "unknown"
    return digest("intake-ip:" + base.HASH + ":" + host)


class SubmitRequest(Input):
    name: str = Field(min_length=2, max_length=100)
    telegram: str = Field(pattern=r"^\+[1-9]\d{7,14}$")
    whatsapp: str = Field(pattern=r"^\+[1-9]\d{7,14}$")
    unit: str = Field(min_length=2, max_length=100)
    group: str = Field(min_length=2, max_length=100)
    mode: Literal["clock", "ok", "closed"]
    guide_name: str | None = Field(default=None, max_length=100)
    trigger_text: str | None = Field(default=None, max_length=96)
    body: str = Field(min_length=1, max_length=1000)
    dates: list[date] = Field(min_length=1, max_length=MAX_DATES)
    hour: str = Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    consent: Literal[True]
    challenge: str = Field(min_length=40, max_length=60, pattern=r"^[A-Za-z0-9_-]+$")
    answer: int = Field(ge=0, le=100)
    website: str = Field(default="", max_length=200)


class Review(Input):
    action: Literal["approve", "reject"]
    guide: int | None = Field(default=None, gt=0, lt=2**52)
    trigger_text: str | None = Field(default=None, min_length=1, max_length=96)


@app.get("/api/intake/challenge")
async def challenge(request: Request, c=Depends(db)):
    ensure(not base.DEMO, "Formulário público indisponível na demonstração.", 403)
    address = client_key(request)
    token = secrets.token_urlsafe(32)
    a,b = secrets.randbelow(12)+3,secrets.randbelow(12)+3
    async with c.transaction():
        await c.execute("SELECT pg_advisory_xact_lock(hashtextextended($1::text,91721))", address)
        await c.execute("DELETE FROM intake_challenges WHERE expires < now()-interval '24 hours'")
        count = await c.fetchval("""SELECT count(*) FROM intake_challenges
            WHERE client_hash=$1 AND created>now()-interval '10 minutes'""", address)
        ensure(count < 120, "Muitas tentativas. Aguarde alguns minutos.", 429)
        await c.execute("""INSERT INTO intake_challenges(token_hash,client_hash,answer,expires)
            VALUES($1,$2,$3,now()+($4::int * interval '1 hour'))""", digest(token), address, a+b, CHALLENGE_HOURS)
    return {"token":token,"question":f"{a} + {b}","now":now(),"max_dates":MAX_DATES,"max_days":MAX_DAYS,"expires_in":CHALLENGE_HOURS*3600}


def intake_error(code, message, status=422):
    # Preserve the string detail for previously loaded frontend versions.
    return HTTPException(status, message, headers={"X-Intake-Error": code})


def receipt(row):
    return {"receipt":str(row["id"]).split("-")[0].upper(),
            "count":len(row["scheduled"]), "total":sum(row["prices"]),
            "status":row["status"]}


def same_request(row, data, when):
    return (row["name"] == data.name and row["telegram_phone"] == data.telegram
            and row["whatsapp"] == data.whatsapp and row["unit_name"] == data.unit
            and row["group_name"] == data.group and row["mode"] == data.mode
            and row["guide_name"] == ((data.guide_name or None) if data.mode == "ok" else None)
            and row["trigger_text"] == ((data.trigger_text or "OK") if data.mode == "ok" else None)
            and row["body"] == data.body and list(row["scheduled"]) == when)


@app.post("/api/intake")
async def submit_request(data: SubmitRequest, request: Request, c=Depends(db)):
    ensure(not base.DEMO, "Formulário público indisponível na demonstração.", 403)
    ensure(not data.website, "Não foi possível processar o formulário.", 422)
    ensure(len(set(data.dates)) == len(data.dates), "Selecione datas diferentes.", 422)
    hh,mm = map(int,data.hour.split(":"))
    when = [datetime.combine(d,time(hh,mm),BRT) for d in sorted(data.dates)]
    key = digest(data.challenge)
    address = client_key(request)
    failure = None
    # The unpredictable, single-use challenge token identifies this form.
    # Do not bind proof to IP: mobile networks and reverse proxies can change IP
    # during the form. IP is still used to limit issuance/submission rates.
    # Lock the challenge so concurrent retries can never create two requests.
    async with c.transaction():
        proof = await c.fetchrow("""SELECT answer,attempts,used,expires
            FROM intake_challenges WHERE token_hash=$1 FOR UPDATE""", key)
        if not proof:
            raise intake_error("challenge_expired", "Verificação expirada. Gere uma nova pergunta.")
        if proof["used"]:
            # A slow/lost response must not turn a committed request into an
            # apparent failure or create a duplicate. Only replay an identical
            # submission with the correct secret answer and token.
            row = await c.fetchrow("SELECT * FROM intake_requests WHERE challenge_hash=$1",key)
            if proof["answer"] == data.answer and row and same_request(row,data,when):
                return receipt(row)
            raise intake_error("challenge_used","Esta verificação já foi usada. Confira se o pedido foi recebido antes de criar outro.",409)
        stamp = now()
        if proof["expires"] <= stamp or proof["attempts"] >= MAX_ATTEMPTS:
            raise intake_error("challenge_expired","Verificação expirada ou limite de tentativas atingido. Gere uma nova pergunta.")
        if proof["answer"] != data.answer:
            await c.execute("UPDATE intake_challenges SET attempts=attempts+1 WHERE token_hash=$1",key)
            if proof["attempts"]+1 >= MAX_ATTEMPTS:
                failure = intake_error("challenge_expired","Limite de tentativas atingido. Gere uma nova pergunta.")
            else:
                failure = intake_error("challenge_wrong","A soma está incorreta. Confira a resposta e tente novamente.")
        else:
            # Validate dates after idempotent replay: an existing request's
            # protocol remains retrievable even if its scheduled time passed.
            ensure(all(stamp < d and d.date() <= stamp.date()+timedelta(days=MAX_DAYS) for d in when),
                   f"Escolha horários futuros nos próximos {MAX_DAYS} dias.", 422)
            costs = [price_for(stamp,d) for d in when]
            await c.execute("SELECT pg_advisory_xact_lock(hashtextextended($1::text,91722))", address)
            await c.execute("SELECT pg_advisory_xact_lock(hashtextextended($1::text,91723))", data.telegram)
            # Allow unrelated clients sharing a mobile carrier/proxy IP;
            # maintain the stricter per-phone and broader per-IP limits.
            phone_entries = await c.fetchval("""SELECT count(*) FROM intake_requests
                WHERE created>now()-interval '1 hour' AND telegram_phone=$1""",data.telegram)
            ip_entries = await c.fetchval("""SELECT count(*) FROM intake_requests
                WHERE created>now()-interval '1 hour' AND client_hash=$1""",address)
            ensure(phone_entries<12 and ip_entries<120,"Muitas solicitações recentes. Aguarde ou fale com o atendimento.",429)
            row=await c.fetchrow("""INSERT INTO intake_requests
                (name,telegram_phone,whatsapp,unit_name,group_name,mode,guide_name,trigger_text,body,
                 scheduled,prices,consent_at,client_hash,challenge_hash)
                VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14)
                RETURNING id,scheduled,prices,status""",
                data.name,data.telegram,data.whatsapp,data.unit,data.group,data.mode,
                (data.guide_name or None) if data.mode=="ok" else None,
                (data.trigger_text or "OK") if data.mode=="ok" else None,
                data.body,when,costs,stamp,address,key)
            await c.execute("UPDATE intake_challenges SET used=true WHERE token_hash=$1",key)
    # Incorrect answers must commit the attempt counter (not roll it back).
    if failure:
        raise failure
    return receipt(row)


@app.get("/api/intake/requests")
async def list_requests(status: Literal["pending","approved","rejected","all"]="pending", q: str="", offset:int=0,c=Depends(admin)):
    rows=await c.fetch("""SELECT id,created,status,reviewed,name,telegram_phone,whatsapp,unit_name,group_name,
        mode,guide_name,trigger_text,body,scheduled,prices,
          ARRAY(SELECT b.id FROM bookings b WHERE b.intake_id=intake_requests.id ORDER BY b.scheduled) AS bookings
        FROM intake_requests WHERE ($1='all' OR status=$1)
        AND (name ILIKE '%'||$2||'%' OR telegram_phone ILIKE '%'||$2||'%' OR group_name ILIKE '%'||$2||'%'
             OR id::text ILIKE $2||'%')
        ORDER BY created DESC LIMIT 50 OFFSET $3""",status,q[:100],max(0,offset))
    return [dict(x) for x in rows]


@app.post("/api/intake/requests/{rid}")
async def review_request(rid:UUID,data:Review,c=Depends(admin)):
    async with c.transaction():
        row=await c.fetchrow("SELECT * FROM intake_requests WHERE id=$1 FOR UPDATE",rid)
        ensure(row,"Solicitação não encontrada.",404)
        ensure(row["status"]=="pending","Esta solicitação já foi analisada.")
        if data.action=="reject":
            await c.execute("UPDATE intake_requests SET status='rejected',reviewed=now() WHERE id=$1",rid)
            return {"status":"rejected"}
        ensure(all(d>now() for d in row["scheduled"]), "Uma ou mais datas já passaram. Solicite um novo formulário.")
        if row["mode"]=="ok":
            ensure(data.guide,"Informe o ID numérico da guia autorizada para o gatilho.",422)
        # Never overwrite a pre-existing customer's identity from a public request.
        customer=await c.fetchval("""INSERT INTO customers(name,phone) VALUES($1,$2)
            ON CONFLICT(phone) DO NOTHING RETURNING id""",row["name"],row["telegram_phone"])
        if not customer:
            customer=await c.fetchval("SELECT id FROM customers WHERE phone=$1",row["telegram_phone"])
        ids=[]
        for when,price in zip(row["scheduled"],row["prices"]):
            bid=await c.fetchval("""INSERT INTO bookings
                (customer,created,scheduled,price,state,group_name,mode,guide,trigger_text,body,consent,
                 visitor_name,whatsapp,unit_name,delivery,intake_id)
                VALUES($1,$2,$3,$4,'unpaid',$5,$6,$7,$8,$9,$10,$11,$12,$13,'managed',$14)
                ON CONFLICT DO NOTHING RETURNING id""",
                customer,row["created"],when,price,row["group_name"],row["mode"],
                data.guide if row["mode"]=="ok" else None,
                (data.trigger_text or row["trigger_text"] or "OK") if row["mode"]=="ok" else None,
                row["body"],row["consent_at"],row["name"],row["whatsapp"],row["unit_name"],rid)
            ensure(bid,"Já existe uma reserva para esse número em uma das datas/horários. Nenhuma reserva foi criada.")
            ids.append(bid)
            await record(c,bid,"create")
            await record(c,bid,"consent")
        await c.execute("UPDATE intake_requests SET status='approved',reviewed=now() WHERE id=$1",rid)
    return {"status":"approved","bookings":ids}
