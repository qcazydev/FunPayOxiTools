import unittest
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, MagicMock

from main import build, handle, keyboard, notify, screen
from orders import add, connect, parse, summary


class Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = connect(":memory:")
        self.addCleanup(self.db.close)
        self.user = {}

    def send(self, cmd, text=None):
        body, rows = screen(self.db, self.user, cmd, text)
        keyboard(rows).to_dict()
        return body, rows

    def test_import(self):
        _, rows = self.send("input", "Заказ #A12B3 на 1 599,20 ₽")
        save = rows[0][0][1]
        self.assertIn("1599,20", self.send(save)[0])
        self.assertIn("устарел", self.send(save)[0])
        self.assertFalse(add(self.db, parse("a12b3 30 Книга")))
        self.assertIn("1599,20", self.send("input", "#a12b3")[0])

    def test_invalid(self):
        for text in [
            "#ABCD 300 ₽ и 40 ₽",
            "ABCD 0 Игра",
            "ABCD -15 Игра",
            "#ABCD #DEF1 20 ₽",
        ]:
            with self.assertRaises(ValueError):
                parse(text)

    def test_pages(self):
        for i in range(10):
            add(self.db, (f"ABCD{i}", 50, "Товар"))
        self.assertEqual(len(self.send("all:1")[1]), 4)
        self.send("set:ABCD0:done")
        self.assertIn("0,50", summary(self.db))
        self.assertEqual(len(self.send("active:1")[1]), 3)

    def test_templates(self):
        self.send("write")
        self.send("input", "Спасибо за заказ!")
        self.assertEqual(self.send("reply:1")[0], "Спасибо за заказ!")
        self.assertEqual(len(self.send("remove:1")[1]), 2)

    async def test_alarm(self):
        bot = AsyncMock()
        add(self.db, parse("AB12 9 Игра"))
        self.send("alarm:AB12:15")
        self.db.execute("UPDATE orders SET due=1")
        await notify(bot, self.db, 123)
        await notify(bot, self.db, 123)
        bot.send_message.assert_awaited_once()
        self.send("alarm:AB12:15")
        self.send("set:AB12:done")
        self.assertIsNone(self.db.execute("SELECT due FROM orders").fetchone()[0])

    async def test_access(self):
        app = build("123:dummy", 42, ":memory:")
        self.addCleanup(app.bot_data["db"].close)
        ctx = MagicMock(bot_data=app.bot_data, user_data={})
        update = MagicMock(callback_query=None)
        update.effective_message = AsyncMock(text="/start")
        chat = update.effective_chat
        chat.type = "private"
        chat.id = update.effective_user.id = 1
        await handle(update, ctx)
        update.effective_message.reply_text.assert_not_awaited()
        chat.id = update.effective_user.id = 42
        await handle(update, ctx)
        update.effective_message.reply_text.assert_awaited_once()

    def test_persistence(self):
        with TemporaryDirectory() as folder:
            path = folder + "/data/test.db"
            db = connect(path)
            add(db, parse("ABCD 10 Игра"))
            db.close()
            db = connect(path)
            self.assertIn("Новый · 1", summary(db))
            db.close()
