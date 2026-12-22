"""Run with python -m unittest discover -s tests -p test_preflight.py."""
import asyncio
import unittest
from datetime import timedelta
from unittest.mock import AsyncMock, patch

from server import preflight as pf
from server.domain import now


class Connection:
    def __init__(self):
        self.disconnected = asyncio.get_running_loop().create_future()
        self.disconnect = AsyncMock()
        self.connect = AsyncMock()
        self.get_me = AsyncMock(return_value=True)


class SessionTests(unittest.IsolatedAsyncioTestCase):
    def test_schedule(self):
        when = now()
        at = when - pf.LEAD
        self.assertGreaterEqual(pf.LEAD, timedelta(hours=1))
        self.assertEqual(pf.next_check(at, when, "ok"), when - timedelta(minutes=15))
        self.assertEqual(pf.next_check(when - pf.SECOND, when, "ok"), when)
        self.assertEqual(pf.next_check(at, when, "network"), at + timedelta(minutes=1))
        self.assertGreater(pf.next_check(at, when, "limit", 300), at + timedelta(seconds=300))
        self.assertEqual(pf.next_check(at, when, "session"), when)

    async def test_probe_no_login_or_send(self):
        for authorized, expected in [(True, "ok"), (None, "session")]:
            client = Connection()
            client.get_me.return_value = authorized
            result = await pf.probe(lambda _: client, "fake", self.fail)
            self.assertEqual(result, (expected, 0))
            client.disconnect.assert_awaited_once()

    async def test_network_probe(self):
        client = Connection()
        client.connect.side_effect = ConnectionError()
        result = await pf.probe(lambda _: client, "fake", lambda _: ("network", 0))
        self.assertEqual(result, ("network", 0))
        client.get_me.assert_not_awaited()
        client.disconnect.assert_awaited_once()

    async def test_recovery_before_claim(self):
        first, second = Connection(), Connection()
        clients = iter([first, second])
        prepare = AsyncMock(side_effect=[ConnectionError(), None])
        with patch.object(pf.asyncio, "sleep", new_callable=AsyncMock) as pause:
            result = await pf.prepare_with_retry(lambda: next(clients), prepare,
                now() + timedelta(minutes=1), (OSError,), "fake")
            pause.assert_awaited_once_with(1)
        self.assertEqual(result, (second, None))
        first.disconnect.assert_awaited_once()
        second.disconnect.assert_not_awaited()

    async def test_disconnect_during_wait(self):
        client = Connection()
        client.disconnected.set_result(None)
        with self.assertRaises(ConnectionError):
            await pf.listen(client, asyncio.Event().wait())

    async def test_trigger_returns(self):
        client = Connection()
        await pf.listen(client, asyncio.sleep(0))
        self.assertFalse(client.disconnected.cancelled())

    async def test_cancel_closes_client(self):
        client = Connection()
        started = asyncio.Event()

        async def prepare(conn):
            started.set()
            await asyncio.Event().wait()

        task = asyncio.create_task(pf.prepare_with_retry(lambda: client, prepare,
            now() + timedelta(minutes=1), (OSError,), "fake"))
        await started.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        client.disconnect.assert_awaited_once()

    async def test_no_retry_after_deadline(self):
        with self.assertRaises(ConnectionError):
            await pf.prepare_with_retry(self.fail, self.fail, now(), (OSError,), "fake")

    async def test_busy_account_skips_probe(self):
        from unittest.mock import MagicMock
        pool, conn = MagicMock(), MagicMock()
        pool.acquire.return_value.__aenter__.return_value = conn
        conn.fetchval = AsyncMock(return_value=False)
        await pf.check_one(pool, {"owner": "fake"}, pf.MARGIN, self.fail, self.fail)
        conn.fetchrow.assert_not_called()
