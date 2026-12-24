import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from aiogram import Bot
from aiogram.types import Update

from core import Plugins, Store, amount
from main import ROOT, Menu, dispatcher


class TestOxi(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.s = Store(self.path / "test.sqlite")
        self.addCleanup(self.s.db.close)
        self.m = Menu(self.s, ROOT / "plugins", self.path)

    def test_orders(self):
        self.m.page("add")
        self.m.page("home", "AB1 | Товар | 100,20 | 30")
        with self.assertRaises(sqlite3.IntegrityError):
            self.s.add("ab1|Другой|3|1")
        self.m.page("done:1")
        with self.assertRaises(ValueError):
            self.m.page("done:1")
        self.assertEqual(self.s.stats(1), (1, 10020, 3000))
        self.m.page("refund:1")
        self.assertEqual(self.s.stats(), (0, 0, 0))

    def test_validation(self):
        for v in ("1.235", "-10", "NaN", ""):
            with self.assertRaises(ValueError):
                amount(v)
        self.m.page("add")
        self.m.page("home", "oops")
        self.assertEqual(self.m.pending, "add")
        self.m.page("home", "/start")
        self.assertIsNone(self.m.pending)

    def test_backup(self):
        self.s.add("XYZ|XYZ|23|1")
        other = Store(self.s.backup(self.path))
        self.addCleanup(other.db.close)
        self.assertEqual(other.rows("select ref from orders"), [("XYZ",)])

    def test_plugins(self):
        self.m.page("on:profit")
        p = Plugins(self.s, ROOT / "plugins")
        self.assertIn("profit", p.active)
        self.s.add("A|Title|50|10")
        self.s.transition(1, "done")
        self.assertIn("40.00", p.run("profit"))
        p.set("profit", False)
        self.assertFalse(Plugins(self.s, ROOT / "plugins").active)

    def test_bad_plugin(self):
        (self.path / "broken.py").write_text("API = 2")
        with self.assertLogs("core"):
            self.assertFalse(Plugins(self.s, self.path).set("broken", True))

    def test_templates(self):
        self.m.page("write")
        self.m.page("home", "Спасибо!")
        self.assertEqual(self.m.page("template:1")[0], "Спасибо!")
        self.m.page("delete:1")
        self.assertFalse(self.s.rows("select * from templates"))

    async def test_access(self):
        bot = Bot("123456:fake")
        self.addAsyncCleanup(bot.session.close)
        dp = dispatcher(10, self.m)
        with patch.object(bot.session, "make_request", new_callable=AsyncMock) as send:
            send.return_value = True
            for uid, kind, allowed in [
                (11, "private", False),
                (10, "group", False),
                (10, "private", True),
            ]:
                user = {"id": uid, "is_bot": False, "first_name": "Demo"}
                m = {
                    "message_id": 1,
                    "date": 1700000000,
                    "chat": {"type": kind, "id": uid},
                    "from": user,
                    "text": "/start",
                }
                await dp.feed_update(
                    bot, Update.model_validate({"update_id": 1, "message": m})
                )
                self.assertEqual(send.await_count, int(allowed))
                send.reset_mock()
                q = {
                    "id": "abc",
                    "from": user,
                    "message": m,
                    "chat_instance": "a",
                    "data": "on:profit",
                }
                await dp.feed_update(
                    bot, Update.model_validate({"update_id": 2, "callback_query": q})
                )
                self.assertEqual(send.await_count, 2 * allowed)
                self.assertEqual(self.s.enabled("profit"), allowed)
                send.reset_mock()
