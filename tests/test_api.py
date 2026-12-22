import asyncio
import hashlib
import os
import secrets
from datetime import timedelta

import httpx
import pytest

from server import api
from server.domain import now


@pytest.fixture
async def service(monkeypatch):
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Defina TEST_DATABASE_URL para PostgreSQL de teste.")
    assert url.endswith("_test")
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("LOCAL_HTTP", "1")
    monkeypatch.setattr(api, "DEMO", False)
    monkeypatch.setenv("PUBLIC_ORIGIN", "https://local")
    monkeypatch.setenv("TELEGRAM_CLIENT_ID", "9911")
    monkeypatch.setenv("TELEGRAM_CLIENT_SECRET", "synthetic-secret")
    salt = secrets.token_bytes(16)
    password = secrets.token_urlsafe(24)
    hashed = hashlib.scrypt(
        password.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=64 * 1024**2
    ).hex()
    monkeypatch.setattr(api, "HASH", salt.hex() + "." + hashed)
    async with (
        api.lifespan(api.app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api.app),
            base_url="https://local",
            headers={"X-Azul": "1"},
        ) as client,
    ):
        assert (await client.get("/api/customers")).status_code == 401
        assert (
            await client.post("/api/login", json={"password": password})
        ).status_code == 200
        yield client


async def test_scheduling_and_settlement(service, monkeypatch):
    client = service
    phone = "+5511" + str(secrets.randbelow(10**9)).zfill(9)
    stamp = now() + timedelta(days=1)
    data = {"new": {"name": "Fictício", "phone": phone}, "scheduled": stamp.isoformat()}
    r = await client.post("/api/bookings", json=data)
    assert r.status_code == 200, r.text
    assert r.json()["key"] is None and r.json()["price"] == 6000
    bid = r.json()["id"]
    route = "/api/bookings/" + bid

    async def act(action, **kw):
        return await client.post(route, json=dict(action=action, **kw))

    assert (await act("link")).status_code == 409
    keys = await asyncio.gather(act("pay"), act("pay"))
    assert sorted(k.status_code for k in keys) == [200, 409]
    first = next(k.json()["key"] for k in keys if k.status_code == 200)
    rotated = (await act("link")).json()["key"]
    assert (await client.post("/api/form/info", json={"key": first})).status_code == 404
    form = {
        "key": rotated,
        "visitor_name": "Teste",
        "unit_name": "Ala 1",
        "whatsapp": phone,
        "delivery": "local",
        "group_name": "Grupo de teste",
        "mode": "ok",
        "guide": 789,
        "trigger_text": "OK",
        "body": "Olá",
        "consent": False,
    }
    assert (await client.post("/api/form", json=form)).status_code == 422
    form["consent"] = True
    assert (await client.post("/api/form", json=form)).status_code == 403
    await identity_login(client, monkeypatch, rotated, phone)
    r = await client.post("/api/form", json=form)
    pair = r.json()["pair"]
    assert (await client.post("/api/form", json=form)).status_code == 404
    assert (
        await client.post("/api/agent/prepare", json={"key": pair})
    ).status_code == 404
    pool = api.app.state.db
    await pool.execute(
        "update bookings set scheduled=now()+interval '3 seconds' where id=$1", bid
    )
    agent = secrets.token_urlsafe(32)
    bind = dict(key=pair, agent=agent, phone="+5500000000")
    assert (await client.post("/api/agent/bind", json=bind)).status_code == 403
    bind["phone"] = phone
    r = await client.post("/api/agent/bind", json=bind)
    assert r.status_code == 200, r.text
    assert (await client.post("/api/agent/bind", json=bind)).status_code == 403
    r = await client.post(
        "/api/agent/pulse", json={"keys": [secrets.token_urlsafe(32), agent]}
    )
    assert r.json() == {"live": [1]}
    row = await client.get(route)
    assert row.json()["online"] is True
    assert all(
        v not in row.text
        for v in (agent, first, pair, rotated, "agent_hash", "form_hash")
    )

    async def claim():
        return await client.post("/api/agent/claim", json={"key": agent})

    assert (await claim()).status_code == 409
    await pool.execute(
        "update bookings set scheduled=now()-interval '2 seconds' where id=$1", bid
    )
    claims = await asyncio.gather(*(claim() for i in range(24)))
    assert [r.status_code for r in claims].count(200) == 1
    assert (await act("cancel")).status_code == 409
    assert (
        await client.post("/api/agent/result", json={"key": agent, "outcome": "sent"})
    ).status_code == 200
    assert (await claim()).status_code == 409
    assert (await act("position", position=35)).status_code == 200
    assert (await client.get(route)).json()["refund"] == 3000
    assert (await act("refund")).status_code == 200
    assert (await act("position", position=39)).status_code == 409
    assert (await act("refund")).status_code == 409
    assert (await client.post("/api/logout", json={})).status_code == 200
    assert (await client.get(route)).status_code == 401


async def test_cancel_stops_claim(service):
    data = {
        "new": {
            "name": "Cancelamento",
            "phone": "+5548" + str(secrets.randbelow(10**9)).zfill(9),
        },
        "paid": True,
        "scheduled": (now() + timedelta(hours=4)).isoformat(),
    }
    obj = (await service.post("/api/bookings", json=data)).json()
    route = "/api/bookings/" + obj["id"]
    assert (await service.post(route, json={"action": "cancel"})).status_code == 200
    assert (
        await service.post("/api/form/info", json={"key": obj["key"]})
    ).status_code == 404
    assert (
        await service.post(route, json={"action": "full_refund"})
    ).status_code == 200
    detail = (await service.get(route)).json()
    assert detail["refund"] == detail["price"]


async def identity_login(client, monkeypatch, link, phone, expected="identificado"):
    from urllib.parse import parse_qs, urlparse

    from server import identity

    async def provider(config, code, verifier):
        assert code == "test"
        assert identity.challenge(verifier) == params["code_challenge"][0]
        return phone

    monkeypatch.setattr(identity, "registered_phone", provider)
    response = await client.post("/api/form/login", json={"key": link})
    assert response.status_code == 200
    url = urlparse(response.json()["url"])
    assert url.netloc == "oauth.telegram.org"
    params = parse_qs(url.query)
    assert params["scope"] == ["openid phone"]
    assert link not in url.query
    assert params["redirect_uri"] == ["https://local/api/telegram/callback"]
    assert (
        "HttpOnly" in response.headers["set-cookie"]
        and "Secure" in response.headers["set-cookie"]
    )
    path = identity.CALLBACK + "?state=" + params["state"][0] + "&code=test"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=api.app), base_url="https://local"
    ) as stranger:
        assert (await stranger.get(path)).headers["location"].endswith("invalido")
    old_cookie = client.cookies.get(identity.FLOW)
    cb = await client.get(path)
    assert cb.status_code == 303 and cb.headers["location"] == "/#cadastro/" + expected
    again = await client.get(path, headers={"cookie": identity.FLOW + "=" + old_cookie})
    assert again.headers["location"].endswith("invalido")


async def test_link_bound_to_one_phone_only(service, monkeypatch):
    phone = "+5531" + str(secrets.randbelow(10**9)).zfill(9)
    next_day = now() + timedelta(days=1)
    result = (
        await service.post(
            "/api/bookings",
            json={
                "new": {"name": "Pessoa teste", "phone": phone},
                "scheduled": next_day.isoformat(),
                "paid": True,
            },
        )
    ).json()
    key = result["key"]
    path = "/api/bookings/" + result["id"]
    await service.post("/api/logout", json={})
    info = await service.post("/api/form/info", json={"key": key})
    assert info.json() == dict(identified=False, configured=True, demo=False)
    await identity_login(service, monkeypatch, key, "+5500000000000", "telefone")
    assert not (await service.post("/api/form/info", json={"key": key})).json()[
        "identified"
    ]
    await identity_login(service, monkeypatch, key, phone)
    assert (await service.post("/api/form/info", json={"key": key})).json()[
        "identified"
    ]
    assert (await service.get(path)).status_code == 401
    assert (await service.get("/api/customers")).status_code == 401
    assert (
        await service.post(
            "/api/form/login", json={"key": key, "password": "not-accepted"}
        )
    ).status_code == 422
    data = dict(
        key=key,
        visitor_name="Pessoa teste",
        unit_name="Unidade A",
        whatsapp=phone,
        group_name="Teste",
        mode="ok",
        delivery="manual",
        body="Pedido",
        consent=True,
    )
    assert (
        await service.post("/api/form", json={**data, "otp": "not-accepted"})
    ).status_code == 422
    posted = await service.post("/api/form", json=data)
    assert posted.status_code == 200 and posted.json()["pair"] is None
    assert (await service.post("/api/form", json=data)).status_code == 404
    pool = api.app.state.db
    row = await pool.fetchrow("select * from bookings where id=$1", result["id"])
    assert (
        row["identity_at"]
        and row["consent"]
        and row["pair_hash"] is None
        and row["agent_hash"] is None
    )
    assert not await pool.fetchval(
        "select 1 from visit_login where booking=$1", result["id"]
    )


async def test_revoke_after_login(service, monkeypatch):
    phone = "+5521" + str(secrets.randbelow(10**9)).zfill(9)
    result = (
        await service.post(
            "/api/bookings",
            json={
                "new": {"name": "Cliente teste", "phone": phone},
                "scheduled": (now() + timedelta(days=1)).isoformat(),
                "paid": True,
            },
        )
    ).json()
    key = result["key"]
    await identity_login(service, monkeypatch, key, phone)
    new = (
        await service.post("/api/bookings/" + result["id"], json={"action": "link"})
    ).json()
    assert (await service.post("/api/form/info", json={"key": key})).status_code == 404
    assert not (await service.post("/api/form/info", json={"key": new["key"]})).json()[
        "identified"
    ]
    monkeypatch.delenv("TELEGRAM_CLIENT_SECRET")
    assert (
        await service.post("/api/form/login", json={"key": new["key"]})
    ).status_code == 503


async def test_personal_sessions_programming(service, monkeypatch):
    from server import telelogin
    from cryptography.fernet import Fernet
    from uuid import UUID
    monkeypatch.setenv("SESSION_KEY", Fernet.generate_key().decode())
    uid = secrets.randbelow(10**12)
    phone = "+5511" + str(secrets.randbelow(10**9)).zfill(9)
    token = "fake-login-token-000000000"
    flow = {}

    async def fake_start(scope, input_phone):
        assert input_phone == phone
        assert scope.startswith("personal:")
        flow["scope"] = scope
        return {"stage":"code","token":token}

    async def fake_code(t, code, scope):
        assert (t,code,scope) == (token,"12345",flow["scope"])
        return {"stage":"password","token":token}

    async def fake_password(t,password,scope):
        assert (t,password,scope) == (token," secret ",flow["scope"])
        return {"stage":"done", "user_id":uid, "session_phone":phone,
                "first_name":"Teste Pessoal", "session_enc":telelogin.encrypt_session("fake-session")}

    async def fake_groups(session):
        assert telelogin.decrypt_session(session) == "fake-session"
        return [{"id":"-1001234567890","name":"Grupo teste","access_hash":"9223372036854770000"}]

    monkeypatch.setattr(telelogin,"start_login",fake_start)
    monkeypatch.setattr(telelogin,"submit_code",fake_code)
    monkeypatch.setattr(telelogin,"submit_password",fake_password)
    monkeypatch.setattr(telelogin,"list_groups",fake_groups)

    client = service
    route = "/api/telegram-sessions"
    assert (await client.post(route+"/login/start",json={"phone":phone})).json()["stage"] == "code"
    assert (await client.post(route+"/login/code",json={"token":token,"code":"12345"})).json()["stage"] == "password"
    result = await client.post(route+"/login/password",json={"token":token,"password":" secret "})
    assert result.status_code == 200, result.text
    assert "session_enc" not in result.text and "fake-session" not in result.text
    account = result.json()["account"]
    aid = account["id"]
    ar = route+"/"+aid
    assert any(a["id"]==aid for a in (await client.get(route)).json())
    r = await client.post(ar+"/groups/refresh",json={})
    assert r.status_code==200,r.text
    assert r.json()["groups"] == [{"id":"-1001234567890","name":"Grupo teste"}]
    assert "access_hash" not in r.text
    future = now()+timedelta(hours=1)
    job = {"chat_id":"-1001234567890","scheduled":future.isoformat(),"body":"Teste de mensagem","mode":"clock"}
    assert (await client.post(ar+"/messages",json={**job,"chat_id":"-10099"})).status_code==422
    assert (await client.post(ar+"/messages",json={**job,"mode":"ok"})).status_code==422
    r=await client.post(ar+"/messages",json=job)
    assert r.status_code==200,r.text
    mid=r.json()["id"]
    assert (await client.post(ar+"/messages",json=job)).status_code==409
    row=await api.app.state.db.fetchrow("SELECT * FROM personal_messages WHERE id=$1",UUID(mid))
    assert row["access_hash"] == 9223372036854770000
    assert row["body"] == job["body"]
    assert any(m["id"]==mid for m in (await client.get("/api/personal-messages")).json())
    assert (await client.post("/api/personal-messages/"+mid+"/cancel",json={})).status_code==200
    row=await api.app.state.db.fetchrow("SELECT state FROM personal_messages WHERE id=$1",UUID(mid))
    assert row["state"]=="cancelled"
    assert (await client.post(ar+"/remove",json={})).status_code==200
    assert not any(a["id"]==aid for a in (await client.get(route)).json())
    assert await api.app.state.db.fetchval("SELECT session_enc FROM telegram_accounts WHERE id=$1",UUID(aid)) is None
    assert (await client.post("/api/logout",json={})).status_code==200
    assert (await client.get(route)).status_code==401


async def test_flash_worker_end_to_end(service, monkeypatch):
    """Real PostgreSQL + real worker loop + simulated Telegram transport."""
    from server import agent, delivery
    from telethon import types
    from uuid import UUID

    pool = api.app.state.db
    uid = secrets.randbelow(10**12)
    aid = await pool.fetchval(
        """INSERT INTO telegram_accounts(telegram_id,phone,name,session_enc)
           VALUES($1,'+5511999999999','Flash Teste','encrypted-test') RETURNING id""", uid
    )
    await pool.execute(
        "INSERT INTO telegram_groups(account_id,chat_id,name) VALUES($1,-17,'Grupo teste')", aid
    )
    sent = []

    class Telegram:
        async def connect(self): pass
        @property
        def disconnected(self):
            import asyncio
            return asyncio.get_running_loop().create_future()

        async def get_me(self): return True
        async def get_entity(self, target):
            return types.Chat(id=17,title="Grupo teste",photo=types.ChatPhotoEmpty(),
                              participants_count=3,date=now(),version=1)
        def is_connected(self): return True
        async def __call__(self, request):
            sent.append((request.message, now(), request.random_id))
            await asyncio.sleep(.01)
            return True
        async def disconnect(self): pass

    monkeypatch.setenv("TG_API_ID","12345")
    monkeypatch.setenv("TG_API_HASH","a"*32)
    monkeypatch.setenv("SESSION_KEY","test")
    monkeypatch.setattr(agent,"decrypt_session",lambda data:"test")
    monkeypatch.setattr(agent,"telegram_client",lambda data: Telegram())
    # Use a slow fallback so this test exercises notification pickup.
    monkeypatch.setattr(agent,"POLL",3.0)
    task = asyncio.create_task(agent.worker())

    async def wait_for(predicate, timeout=8):
        async with asyncio.timeout(timeout):
            while True:
                result = await predicate()
                if result:
                    return result
                if task.done():
                    await task
                    raise AssertionError("Worker stopped")
                await asyncio.sleep(.05)

    try:
        async def worker_online():
            r=await service.get("/api/delivery-worker")
            assert r.status_code==200,r.text
            return r.json() if r.json()["online"] else None
        status = await wait_for(worker_online)
        assert status["build"] == delivery.BUILD
        # Listener gets an independent DB connection, allow it to finish subscribing.
        await asyncio.sleep(.25)

        future=now()+timedelta(seconds=2)
        response=await service.post(f"/api/telegram-sessions/{aid}/messages",json={
            "chat_id":"-17","body":"Flash teste","mode":"clock","scheduled":future.isoformat()})
        assert response.status_code==200,response.text
        mid=UUID(response.json()["id"])

        async def completed():
            row=await pool.fetchrow("SELECT * FROM personal_messages WHERE id=$1",mid)
            return row if row["state"] not in ("linked","sending") else None
        row=await wait_for(completed)
        assert row["state"]=="sent",dict(row)
        assert row["prepared_at"]<future
        assert row["attempted_at"]>=future
        assert row["confirmed_at"]>=row["attempted_at"]
        assert row["dispatch_ms"]>=0 and row["telegram_ms"]>=0
        assert len(sent)==1 and sent[0][0]=="Flash teste" and sent[0][1]>=future
        assert await pool.fetchval("SELECT session_enc FROM telegram_accounts WHERE id=$1",aid)=="encrypted-test"

        # Unprocessed past jobs become failed, never replayed.
        old=await pool.fetchval("""INSERT INTO personal_messages(account_id,scheduled,chat_id,group_name,body,mode)
            VALUES($1,now()-interval '1 minute',-17,'Grupo teste','Não enviar','clock') RETURNING id""",aid)
        r=await service.get("/api/personal-messages")
        assert r.status_code==200,r.text
        expired=await pool.fetchrow("SELECT state,reason FROM personal_messages WHERE id=$1",old)
        assert dict(expired)=={"state":"failed","reason":"not_processed"}

        # Cancel an armed future job; no request is sent.
        response=await service.post(f"/api/telegram-sessions/{aid}/messages",json={
            "chat_id":"-17","body":"Cancelar teste","mode":"clock","scheduled":(now()+timedelta(seconds=2)).isoformat()})
        assert response.status_code==200,response.text
        cancel_id=UUID(response.json()["id"])
        async def prepared():
            return await pool.fetchval("SELECT prepared_at FROM personal_messages WHERE id=$1",cancel_id)
        await wait_for(prepared)
        assert (await service.post(f"/api/personal-messages/{cancel_id}/cancel",json={})).status_code==200
        await asyncio.sleep(2.2)
        assert len(sent)==1
        assert await pool.fetchval("SELECT state FROM personal_messages WHERE id=$1",cancel_id)=="cancelled"
    finally:
        task.cancel()
        await asyncio.gather(task,return_exceptions=True)
        await pool.execute("DELETE FROM personal_messages WHERE account_id=$1",aid)
        await pool.execute("DELETE FROM telegram_groups WHERE account_id=$1",aid)
        await pool.execute("DELETE FROM telegram_accounts WHERE id=$1",aid)


async def test_public_intake_moderation_payment_and_privacy(service):
    """Public submit -> moderation -> unpaid bookings -> payment, without a Telegram session."""
    from uuid import UUID

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api.app),
                                 base_url="https://local",headers={"X-Azul":"1"}) as public:
        assert (await public.get("/api/intake/requests")).status_code==401
        challenge=(await public.get("/api/intake/challenge")).json()
        assert challenge["max_dates"]==14
        answer=sum(map(int,challenge["question"].split("+")))
        telegram="+5511"+str(secrets.randbelow(10**9)).zfill(9)
        future=(now()+timedelta(days=2)).date()
        payload={
            "name":"Cliente formulário","telegram":telegram,"whatsapp":telegram,
            "unit":"Unidade A","group":"Grupo de teste","mode":"ok","guide_name":"Guia","trigger_text":"OK",
            "body":"Minha mensagem","dates":[future.isoformat(),(future+timedelta(days=1)).isoformat()],
            "hour":"20:00","consent":True,"challenge":challenge["token"],"answer":answer,
        }
        bad=await public.post("/api/intake",json={**payload,"consent":False})
        assert bad.status_code==422
        bad=await public.post("/api/intake",json={**payload,"answer":answer+1})
        assert bad.status_code==422
        r=await public.post("/api/intake",json=payload)
        assert r.status_code==200,r.text
        assert r.json()["count"]==2 and r.json()["total"]==12000
        assert "telegram" not in r.text and "body" not in r.text
        replay=await public.post("/api/intake",json=payload)
        assert replay.status_code==200 and replay.json()==r.json()
        assert (await public.post("/api/intake",json={**payload,"body":"alterada"})).status_code==409
        listed=await service.get("/api/intake/requests",params={"q":telegram})
        assert listed.status_code==200,listed.text
        row=listed.json()[0]
        assert row["status"]=="pending" and row["body"]==payload["body"]
        assert row["bookings"]==[]
        rid=row["id"]
        assert (await public.post("/api/intake/requests/"+rid,json={"action":"approve","guide":123})).status_code==401
        blocked=await service.post("/api/intake/requests/"+rid,json={"action":"approve"})
        assert blocked.status_code==422
        r=await service.post("/api/intake/requests/"+rid,json={"action":"approve","guide":123456,"trigger_text":"OK"})
        assert r.status_code==200,r.text
        assert len(r.json()["bookings"])==2
        assert (await service.post("/api/intake/requests/"+rid,json={"action":"approve","guide":123456})).status_code==409
        bid=r.json()["bookings"][0]
        booking=(await service.get("/api/bookings/"+bid)).json()
        assert booking["state"]=="unpaid" and booking["intake_id"]==rid
        assert booking["body"]==payload["body"] and booking["mode"]=="ok" and booking["guide"]==123456
        assert booking["identity_at"] is None and not booking["has_session"]
        paid=await service.post("/api/bookings/"+bid,json={"action":"pay"})
        assert paid.status_code==200,paid.text
        booking=(await service.get("/api/bookings/"+bid)).json()
        assert booking["state"]=="ready" and booking["paid"] and booking["body"]==payload["body"]
        assert booking["guide"]==123456 and booking["delivery"]=="managed"
        assert not booking["has_session"] and not booking["chat_id"]
        wrong=await service.post("/api/bookings/"+bid+"/login/start",json={"phone":"+5511999990000"})
        assert wrong.status_code==422,wrong.text
        assert (await service.post("/api/bookings/"+bid,json={"action":"link"})).status_code==409
        if (api.ROOT.parent / "web" / "dist" / "index.html").exists():
            page=await public.get("/solicitar")
            assert page.status_code==200 and "Magnata Telegramas" in page.text

        # Another request with the same client/time cannot overwrite those bookings.
        c2=(await public.get("/api/intake/challenge")).json()
        r2=await public.post("/api/intake",json={**payload,"challenge":c2["token"],"answer":sum(map(int,c2["question"].split("+")))})
        assert r2.status_code==200
        row2=(await service.get("/api/intake/requests",params={"q":telegram})).json()[0]
        dupe=await service.post("/api/intake/requests/"+row2["id"],json={"action":"approve","guide":123456})
        assert dupe.status_code==409
        rejected=await service.post("/api/intake/requests/"+row2["id"],json={"action":"reject"})
        assert rejected.status_code==200

        # The existing managed worker sees a real booking only after payment,
        # authorized session and group selection (simulated by test-only DB values).
        from server import agent
        from uuid import UUID
        pool=api.app.state.db
        await pool.execute("UPDATE bookings SET scheduled=now()+interval '2 minutes' WHERE id=$1", UUID(bid))
        assert UUID(bid) not in {r["id"] for r in await agent.fetch_due(pool)}
        await pool.execute("""UPDATE bookings SET state='linked',session_enc='synthetic-session',
            chat_id=-77,session_phone=$2 WHERE id=$1""", UUID(bid), telegram)
        due=next(r for r in await agent.fetch_due(pool) if r["id"]==UUID(bid))
        assert due["body"]==payload["body"] and due["mode"]=="ok" and due["guide"]==123456
        await pool.execute("UPDATE bookings SET state='cancelled',session_enc=NULL WHERE id=$1", UUID(bid))

async def test_intake_mobile_network_expiry_and_retries(service):
    """Proof survives IP changes, wrong answers are counted, and retries are atomic."""
    from server.domain import digest

    pool=api.app.state.db
    headers={"X-Azul":"1"}
    addr_a=("198.51.100.10",12345)
    addr_b=("203.0.113.20",45678)
    async with (
        httpx.AsyncClient(transport=httpx.ASGITransport(app=api.app,client=addr_a),base_url="https://local",headers=headers) as first,
        httpx.AsyncClient(transport=httpx.ASGITransport(app=api.app,client=addr_b),base_url="https://local",headers=headers) as second,
    ):
        token=(await first.get("/api/intake/challenge")).json()
        assert token["expires_in"]==7200
        answer=sum(map(int,token["question"].split("+")))
        phone="+5511"+str(secrets.randbelow(10**9)).zfill(9)
        payload={"name":"Cliente teste rede móvel","telegram":phone,"whatsapp":phone,
                 "unit":"Unidade de teste","group":"Grupo de teste","mode":"closed",
                 "body":"Teste local","dates":[(now()+timedelta(days=4)).date().isoformat()],
                 "hour":"20:00","consent":True,"challenge":token["token"],"answer":answer}
        # A different mobile IP must not invalidate a correct arithmetic answer.
        wrong=await second.post("/api/intake",json={**payload,"answer":answer+1})
        assert wrong.status_code==422 and wrong.headers["X-Intake-Error"]=="challenge_wrong"
        assert await pool.fetchval("SELECT attempts FROM intake_challenges WHERE token_hash=$1",digest(token["token"]))==1
        # Parallel clicks / connection retries all receive the exact same protocol.
        replies=await asyncio.gather(*(second.post("/api/intake",json=payload) for _ in range(8)))
        assert all(r.status_code==200 for r in replies), [r.text for r in replies]
        assert len({r.json()["receipt"] for r in replies})==1
        assert await pool.fetchval("SELECT count(*) FROM intake_requests WHERE telegram_phone=$1",phone)==1
        retry=await first.post("/api/intake",json=payload)
        assert retry.status_code==200 and retry.json()==replies[0].json()
        assert (await first.post("/api/intake",json={**payload,"answer":answer+1})).status_code==409
        assert (await first.post("/api/intake",json={**payload,"group":"Outro grupo"})).status_code==409

        # A genuinely expired challenge asks for refresh (not 'wrong answer').
        expired=(await first.get("/api/intake/challenge")).json()
        await pool.execute("UPDATE intake_challenges SET expires=now()-interval '1 second' WHERE token_hash=$1",digest(expired["token"]))
        attempt=await second.post("/api/intake",json={**payload,"challenge":expired["token"],"answer":sum(map(int,expired["question"].split("+")))})
        assert attempt.status_code==422 and attempt.headers["X-Intake-Error"]=="challenge_expired"

        limited=(await first.get("/api/intake/challenge")).json()
        correct=sum(map(int,limited["question"].split("+")))
        limited_payload={**payload,"challenge":limited["token"]}
        for i in range(5):
            attempt=await second.post("/api/intake",json={**limited_payload,"answer":correct+1})
            assert attempt.status_code==422
            assert attempt.headers["X-Intake-Error"]==("challenge_wrong" if i<4 else "challenge_expired")
        assert await pool.fetchval("SELECT attempts FROM intake_challenges WHERE token_hash=$1",digest(limited["token"]))==5
        locked=await second.post("/api/intake",json={**limited_payload,"answer":correct})
        assert locked.status_code==422 and locked.headers["X-Intake-Error"]=="challenge_expired"
        fresh=(await second.get("/api/intake/challenge")).json()
        recovered=await second.post("/api/intake",json={**payload,"challenge":fresh["token"],"answer":sum(map(int,fresh["question"].split("+")))})
        assert recovered.status_code==200

async def test_managed_edit_invalidates_prepared_request(service):
    from server import agent
    from uuid import uuid4
    pool=api.app.state.db
    customer=uuid4()
    phone="+5511"+str(secrets.randbelow(10**9)).zfill(9)
    await pool.execute("INSERT INTO customers(id,name,phone) VALUES($1,'Teste de edição',$2)",customer,phone)
    bid=await pool.fetchval("""INSERT INTO bookings(customer,scheduled,price,state,paid,consent,
        delivery,mode,session_enc,chat_id,body) VALUES($1,now()+interval '2 minutes',6000,
        'linked',now(),now(),'managed','clock','synthetic',-7,'Original') RETURNING id""",customer)
    async def prepared():
        return next(r for r in await agent.fetch_due(pool) if r["id"]==bid)
    before=await prepared()
    day=before["scheduled"].date().isoformat()
    panel=await service.get("/api/panel", params={"start":day,"end":day,"status":"configured"})
    assert panel.status_code==200 and str(bid) in [r["id"] for r in panel.json()["rows"]]
    assert panel.json()["counts"]["configured"]>=1
    res=await service.post(f"/api/bookings/{bid}",json={"action":"edit","body":"Atualizada","mode":"ok","guide":234,"trigger_text":"Pode"})
    assert res.status_code==200,res.text
    assert not await agent.claim(pool,bid,before["revision"])
    await agent.report(pool,bid,"failed","late",before["revision"])
    after=await prepared()
    assert after["body"]=="Atualizada" and after["mode"]=="ok" and after["guide"]==234
    assert after["revision"]!=before["revision"]
    assert await agent.claim(pool,bid,after["revision"])
    assert not await agent.claim(pool,bid,after["revision"])
    await agent.report(pool,bid,"sent")
    assert await pool.fetchval("SELECT state FROM bookings WHERE id=$1",bid)=="sent"
