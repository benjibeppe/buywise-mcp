import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from pydantic import ValidationError

from buywise.carrello import cart_bridge as bridge
from buywise.carrello.cart_bridge import Job

ADD = {
    "action": "add",
    "asin": "B000000001",
    "quantita": 1,
    "venditore": "Test",
    "prezzo_massimo": 999,
}


class BridgeTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.enterContext(patch.dict(os.environ, BUYWISE_CART_DIR=str(self.directory)))
        self.enterContext(patch.object(bridge, "POLL", 0.01))

    def test_allowed_fields(self):
        Job(**ADD, condizione="nuovo")
        Job(action="read")
        Job(action="preview", asin=ADD["asin"])
        Job(action="remove", asin=ADD["asin"], quantita=1)
        for override in (
            {"action": "checkout"},
            {"action": "read"},
            {"action": "preview"},
            {"action": "remove"},
            {"asin": "../1234567"},
            {"venditore": " "},
            {"quantita": 11},
            {"quantita": True},
            {"prezzo_massimo": "999"},
            {"prezzo_massimo": 0},
            {"condizione": "?"},
            {"url": "https://example.com"},
        ):
            with self.subTest(override=override), self.assertRaises(ValidationError):
                Job(**(ADD | override))

    def test_preview_only_accepts_asin(self):
        for args in ({}, {"asin": ADD["asin"], "quantita": 1}, {"asin": "../1234567"}):
            with self.subTest(args=args), self.assertRaises(ValidationError):
                Job(action="preview", **args)

    async def test_roundtrip(self):
        job = Job(**ADD)
        task = asyncio.create_task(bridge.submit(job))
        await asyncio.sleep(0)
        (request,) = self.directory.glob("*.request")
        self.assertEqual(request.stat().st_mode & 0o077, 0)
        handler = Mock(return_value={"ok": True})
        bridge._process(request, handler)
        self.assertEqual(await task, {"ok": True})
        self.assertEqual(list(self.directory.iterdir()), [])
        handler.assert_called_once_with(job)

    async def test_worker_failure_is_private(self):
        task = asyncio.create_task(bridge.submit(Job(**ADD)))
        await asyncio.sleep(0)
        (request,) = self.directory.glob("*.request")
        bridge._process(request, Mock(side_effect=RuntimeError("dati personali")))
        self.assertEqual(await task, bridge.UNKNOWN)
        self.assertEqual(list(self.directory.iterdir()), [])

    async def test_offline(self):
        with patch.object(bridge, "START_TIMEOUT", 0):
            self.assertEqual(await bridge.submit(Job(**ADD)), bridge.UNAVAILABLE)
        self.assertEqual(list(self.directory.iterdir()), [])

    async def test_cancel(self):
        task = asyncio.create_task(bridge.submit(Job(**ADD)))
        await asyncio.sleep(0)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_worker_checks(self):
        request = self.directory / "test.request"
        handler = Mock()
        request.write_text(Job(**ADD).model_dump_json())
        os.utime(request, (1, 1))
        bridge._process(request, handler)
        request.write_text('{"action":"checkout"}')
        with self.assertRaises(ValidationError):
            bridge._process(request, handler)
        target = self.directory / "safe"
        target.write_text(Job(**ADD).model_dump_json())
        request.symlink_to(target)
        with self.assertRaises(OSError):
            bridge._process(request, handler)
        handler.assert_not_called()
        self.assertTrue(target.exists())
