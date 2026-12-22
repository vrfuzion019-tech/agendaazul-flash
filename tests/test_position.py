"""Extração do ID da mensagem enviada (base da posição detectada). Sem Telegram externo."""
from datetime import datetime, timedelta, timezone

from telethon import types

from server.agent import count_position, sent_message_id


def _updates(*updates):
    return types.Updates(updates=list(updates), users=[], chats=[], date=datetime.now(timezone.utc), seq=0)


def test_sent_message_id_short():
    d = datetime.now(timezone.utc)
    assert sent_message_id(types.UpdateShortSentMessage(id=99, pts=1, pts_count=1, date=d)) == 99


def test_sent_message_id_from_message_id_update():
    assert sent_message_id(_updates(types.UpdateMessageID(id=42))) == 42


def test_sent_message_id_from_channel_message():
    d = datetime.now(timezone.utc)
    message = types.Message(id=777, date=d, peer_id=types.PeerChannel(channel_id=1))
    assert sent_message_id(_updates(types.UpdateNewChannelMessage(message=message, pts=1, pts_count=1))) == 777


def test_sent_message_id_absent():
    assert sent_message_id(None) is None
    assert sent_message_id(_updates()) is None


class _Msg:
    def __init__(self, id, date):
        self.id = id
        self.date = date


class _FakeClient:
    def __init__(self, msgs):
        self._msgs = msgs

    def iter_messages(self, target, offset_id=None, limit=None):
        async def gen():
            for m in self._msgs:
                yield m
        return gen()


async def test_count_position_stops_at_trigger():
    t = datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)
    msgs = [
        _Msg(103, t + timedelta(seconds=30)),
        _Msg(102, t + timedelta(seconds=10)),
        _Msg(100, t),
        _Msg(99, t - timedelta(seconds=1)),
    ]
    assert await count_position(_FakeClient(msgs), None, 103, t) == 3


async def test_count_position_empty():
    t = datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)
    assert await count_position(_FakeClient([]), None, 100, t) is None


async def test_count_position_subsecond_trigger_includes_own_message():
    # Gatilho com fração; Telegram trunca a data da mensagem para o segundo.
    t = datetime(2026, 12, 19, 12, 0, 0, 123456, tzinfo=timezone.utc)
    whole = t.replace(microsecond=0)
    msgs = [_Msg(100, whole), _Msg(99, whole - timedelta(seconds=5))]
    assert await count_position(_FakeClient(msgs), None, 100, t) == 1

async def test_burst_and_anchor():
    t=datetime.now(timezone.utc).replace(microsecond=0)
    msgs=[_Msg(i,t) for i in range(160,99,-1)]
    assert await count_position(_FakeClient(msgs),None,160,t,100)==60
    assert await count_position(_FakeClient(msgs),None,160,t,159)==1
    assert await count_position(_FakeClient(msgs[1:]),None,160,t,100) is None
    msgs[2].action=True
    assert await count_position(_FakeClient(msgs),None,160,t,100)==59


async def test_limit():
    t=datetime.now(timezone.utc)
    msgs=[_Msg(i,t) for i in range(5001,0,-1)]
    assert await count_position(_FakeClient(msgs),None,5001,t) is None


def test_id_matches_request():
    from types import SimpleNamespace as NS
    updates=_updates(types.UpdateMessageID(id=1,random_id=1),types.UpdateMessageID(id=2,random_id=2))
    assert sent_message_id(updates,NS(random_id=2))==2
