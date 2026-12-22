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
    def __init__(self, date):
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
        _Msg(t + timedelta(seconds=30)),
        _Msg(t + timedelta(seconds=10)),
        _Msg(t),
        _Msg(t - timedelta(seconds=1)),
    ]
    assert await count_position(_FakeClient(msgs), None, 100, t) == 3


async def test_count_position_empty():
    t = datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)
    assert await count_position(_FakeClient([]), None, 100, t) == 0