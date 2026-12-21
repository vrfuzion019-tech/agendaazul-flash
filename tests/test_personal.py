"""Testes diretos das novas regras sem PostgreSQL nem Telegram externo."""
import pytest
from types import SimpleNamespace
from uuid import uuid4
from datetime import timedelta

from server import telelogin, personal
from server.domain import now
from fastapi import HTTPException


async def test_login_scope_is_bound(monkeypatch):
    pending = telelogin.PendingLogin("personal:owner", "+5511999999999", SimpleNamespace())
    monkeypatch.setattr(telelogin, "_PENDING", {"token":pending})
    with pytest.raises(RuntimeError,match="expirado"):
        await telelogin.submit_code("token","12345","personal:other")
    await telelogin.cancel_login("token","personal:other")
    assert telelogin._PENDING["token"] is pending
    pending.stage="password"
    with pytest.raises(RuntimeError,match="expirado"):
        await telelogin.submit_password("token","secret","personal:other")


class Transaction:
    async def __aenter__(self): return self
    async def __aexit__(self,*exc): return False


class FakeDatabase:
    def __init__(self, *, clash=False, group=True):
        self.aid=uuid4()
        self.clash=clash
        self.group=group
        self.saved=None
    def transaction(self): return Transaction()
    async def execute(self,query,*args): return "UPDATE 0"
    async def fetchrow(self, query, *args):
        if "FROM telegram_accounts" in query:
            return {"session_enc":"encrypted"}
        if "FROM telegram_groups" in query:
            return {"chat_id":-1001234567890,"access_hash":9223372036854770000,"name":"Grupo"} if self.group else None
        if "INSERT INTO telegram_accounts" in query:
            return {"id":self.aid,"name":"Teste","phone":"+5511999999999","connected_at":now()}
        raise AssertionError(query)
    async def fetchval(self,query,*args):
        if "SELECT EXISTS" in query: return self.clash
        if "INSERT INTO personal_messages" in query:
            self.saved=args
            return uuid4()
        raise AssertionError(query)


async def test_save_login_does_not_expose_credentials():
    c=FakeDatabase()
    result=await personal.save_login(c,{"stage":"done","user_id":123,"session_phone":"+5511999999999","first_name":"Teste","session_enc":"secret"})
    assert result["stage"]=="done"
    assert result["account"]["id"]==c.aid
    assert "session_enc" not in str(result) and "secret" not in str(result)


async def test_only_listed_group_can_be_scheduled():
    data=personal.Program(chat_id="-1001234567890", scheduled=now()+timedelta(hours=1),body="Teste")
    c=FakeDatabase()
    r=await personal.program(c.aid,data,c)
    assert r["id"] and c.saved[2:6]==(-1001234567890,9223372036854770000,"Grupo","Teste")
    with pytest.raises(HTTPException) as err:
        await personal.program(c.aid,data,FakeDatabase(group=False))
    assert err.value.status_code==422
    with pytest.raises(HTTPException) as err:
        await personal.program(c.aid,data,FakeDatabase(clash=True))
    assert err.value.status_code==409
    with pytest.raises(HTTPException) as err:
        await personal.program(c.aid,data.model_copy(update={"mode":"ok"}),c)
    assert err.value.status_code==422


class FakeMessage:
    def __init__(self, mid, text, code=None):
        self.id=mid
        self.message=text
        self._code=code
    def get_entities_text(self, cls):
        return [(cls,self._code)] if self._code else []


class FakeReader:
    def __init__(self, incoming, authorized=True, user_id=123):
        self.incoming=incoming
        self.authorized=authorized
        self.user_id=user_id
    async def connect(self): pass
    async def disconnect(self): pass
    async def is_user_authorized(self): return self.authorized
    async def get_me(self): return SimpleNamespace(id=self.user_id,bot=False,phone="5511999999999",first_name="Teste")
    async def get_messages(self, peer, limit=1): return []
    async def iter_messages(self, peer, min_id=0, limit=10):
        for m in self.incoming:
            if m.id>min_id: yield m


class FakeFresh:
    def __init__(self, sign_error=None, user_id=123):
        self.sign_error=sign_error
        self.user_id=user_id
        self.signed=False
    async def connect(self): pass
    async def disconnect(self): pass
    async def send_code_request(self, phone): return SimpleNamespace(phone_code_hash="hash")
    async def sign_in(self, **kwargs):
        if self.sign_error: raise self.sign_error
        self.signed=True
    async def get_me(self): return SimpleNamespace(id=self.user_id,bot=False,phone="5511999999999",first_name="Teste")
    session=SimpleNamespace(save=lambda:"new-session")


def setup_relogin(monkeypatch, reader, fresh):
    clients=iter([reader,fresh])
    monkeypatch.setattr(telelogin,"decrypt_session",lambda token:"raw")
    monkeypatch.setattr(telelogin,"encrypt_session",lambda raw:"enc:"+raw)
    monkeypatch.setattr(telelogin,"telegram_client",lambda session="":next(clients))
    monkeypatch.setattr(telelogin.asyncio,"sleep",lambda s:_noop())

async def _noop(): pass


async def test_relogin_reads_code_from_own_account(monkeypatch):
    reader=FakeReader([FakeMessage(10,"Código de login: 24681. Não informe a ninguém.",code="24681")])
    fresh=FakeFresh()
    setup_relogin(monkeypatch,reader,fresh)
    result=await telelogin.relogin("enc:old","+5511999999999")
    assert fresh.signed
    assert result["session_enc"]=="enc:new-session"
    assert result["user_id"]==123
    assert result["session_phone"]=="+5511999999999"


async def test_relogin_keeps_old_session_on_2fa(monkeypatch):
    reader=FakeReader([FakeMessage(11,"Login code: 13579",code="13579")])
    fresh=FakeFresh(sign_error=telelogin.errors.SessionPasswordNeededError(request=None))
    setup_relogin(monkeypatch,reader,fresh)
    with pytest.raises(RuntimeError,match="duas etapas"):
        await telelogin.relogin("enc:old","+5511999999999")


async def test_relogin_rejects_different_account(monkeypatch):
    reader=FakeReader([FakeMessage(12,"Código: 99999",code="99999")])
    fresh=FakeFresh(user_id=999)
    setup_relogin(monkeypatch,reader,fresh)
    with pytest.raises(RuntimeError,match="outra conta"):
        await telelogin.relogin("enc:old","+5511999999999")


async def test_relogin_requires_authorized_session(monkeypatch):
    reader=FakeReader([],authorized=False)
    fresh=FakeFresh()
    setup_relogin(monkeypatch,reader,fresh)
    with pytest.raises(RuntimeError,match="expirou"):
        await telelogin.relogin("enc:old","+5511999999999")


def test_extract_login_code_fallback_without_entity():
    assert telelogin._extract_login_code(FakeMessage(1,"Código de login: 24681. Não informe."))=="24681"
    assert telelogin._extract_login_code(FakeMessage(1,"Mensagem sem código.")) is None


class AutoDatabase:
    def __init__(self, *, account=True, session=None, lock=True, due=False):
        self.bid=uuid4()
        self.aid=uuid4()
        self.account=account
        self.session=session
        self.lock=lock
        self.due=due
        self.updated=None
    def transaction(self): return Transaction()
    async def fetchrow(self, query, *args):
        if "FROM bookings b JOIN customers" in query:
            return {"id":self.bid,"state":"ready","delivery":"managed","consent":now(),"paid":now(),
                    "session_enc":self.session,"phone":"+5511999999999"}
        if "FROM telegram_accounts" in query:
            return {"id":self.aid,"session_enc":"enc:personal"} if self.account else None
        raise AssertionError(query)
    async def fetchval(self, query, *args):
        if "pg_try_advisory_xact_lock" in query: return self.lock
        if "FROM personal_messages" in query: return 1 if self.due else None
        raise AssertionError(query)
    async def execute(self, query, *args):
        if "UPDATE bookings SET session_enc" in query: self.updated=args
        return "UPDATE 1"


async def test_login_auto_reuses_saved_account(monkeypatch):
    from server import api
    async def fake_relogin(session_enc, phone):
        assert session_enc=="enc:personal" and phone=="+5511999999999"
        return {"session_enc":"enc:new","session_phone":phone,"user_id":123,"first_name":"Deyse"}
    monkeypatch.setattr(telelogin,"relogin",fake_relogin)
    c=AutoDatabase()
    r=await api.login_auto(c.bid,c)
    assert r["stage"]=="done"
    assert c.updated==(c.bid,"enc:new","+5511999999999")
    assert "enc:new" not in str(r)


async def test_login_auto_requires_saved_account():
    from server import api
    with pytest.raises(HTTPException) as err:
        await api.login_auto(uuid4(),AutoDatabase(account=False))
    assert err.value.status_code==404


async def test_login_auto_rejects_existing_session():
    from server import api
    with pytest.raises(HTTPException) as err:
        await api.login_auto(uuid4(),AutoDatabase(session="enc:old"))
    assert err.value.status_code==409


async def test_login_auto_respects_worker_lock():
    from server import api
    with pytest.raises(HTTPException) as err:
        await api.login_auto(uuid4(),AutoDatabase(lock=False))
    assert err.value.status_code==409
    with pytest.raises(HTTPException) as err:
        await api.login_auto(uuid4(),AutoDatabase(due=True))
    assert err.value.status_code==409


async def test_wait_clock_fires_on_time_with_sub_ms_spin():
    from server import agent
    when=now()+timedelta(milliseconds=120)
    await agent.wait_clock(when)
    overshoot=(now()-when).total_seconds()
    # Nunca antes do horário; o giro cooperativo mira <1 ms (folga para CI ruidoso).
    assert 0<=overshoot<0.05


async def test_wait_clock_returns_immediately_for_past_target():
    from server import agent
    await agent.wait_clock(now()-timedelta(seconds=1))
