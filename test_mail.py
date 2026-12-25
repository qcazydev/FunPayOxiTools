import os
import unittest
from email.message import EmailMessage
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import funpay_mail as fp
from main import keyboard, screen
from orders import connect


def message(body, sender="notice@funpay.com", kind="plain"):
    msg = EmailMessage()
    msg["From"] = sender
    msg["Subject"] = "Новый заказ"
    msg.set_content(body, subtype=kind)
    return msg.as_bytes()


class MailTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = connect(":memory:")
        self.addCleanup(self.db.close)
        fp.prepare(self.db)
        self.app = SimpleNamespace(
            bot_data={"owner": 42, "db": self.db}, bot=AsyncMock()
        )
        self.cfg = fp.Config("mail.example.org", "demo", "FunPay")

    def test_extract(self):
        self.assertEqual(
            fp.extract(message("Заказ #ABCD1234 на 1 200,50 ₽")), ("ABCD1234", 120050)
        )
        self.assertEqual(
            fp.extract(
                message(
                    '<a href="https://funpay.com/orders/ABCD1234/">Оплачен</a> 200&nbsp;₽',
                    kind="html",
                )
            ),
            ("ABCD1234", 20000),
        )
        self.assertEqual(fp.extract(message("#ABCD 40 ₽ или 50 ₽")), ("ABCD", 0))
        self.assertIsNone(
            fp.extract(message("#ABCD 50 ₽", "notice@funpay.com.example.org"))
        )
        self.assertEqual(fp.extract(message("#ABCD #DEF1 20 ₽")), ("", 0))

    @patch.dict(os.environ, FP_IMAP_PASSWORD="dummy")
    @patch("funpay_mail.imaplib.IMAP4_SSL")
    async def test_poll_and_resume(self, client):
        box = client.return_value.__enter__.return_value
        box.select.return_value = ("OK", [b"3"])
        box.response.side_effect = lambda name: (
            name,
            [b"17" if name == "UIDVALIDITY" else str(self.next_uid).encode()],
        )
        self.next_uid = 10
        await fp.sync(self.app, self.cfg, keyboard)
        box.select.assert_called_with("FunPay", readonly=True)
        box.uid.assert_not_called()
        self.next_uid = 11
        raw = message("#ABCD 25 ₽")
        box.uid.side_effect = [("OK", [b"10"]), ("OK", [(b"x", raw)])]
        await fp.sync(self.app, self.cfg, keyboard)
        self.app.bot_data = {"owner": 42, "db": self.db}
        await fp.sync(self.app, self.cfg, keyboard)
        self.app.bot.send_message.assert_awaited_once()
        opts = self.app.bot.send_message.await_args.kwargs
        action = opts["reply_markup"].inline_keyboard[0][0].callback_data
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM orders").fetchone()[0], 0
        )
        self.assertIn("25,00", screen(self.db, {}, action)[0])
        self.assertIn("устарел", screen(self.db, {}, action)[0])

    @patch("funpay_mail.fetch", return_value=(5, [(1, None), (2, ("TEST", 100))]))
    async def test_retry(self, fetch):
        self.app.bot.send_message.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            await fp.sync(self.app, self.cfg, keyboard)
        self.assertEqual(self.db.execute("SELECT uid FROM fp_cursor").fetchone()[0], 1)
        self.app.bot.send_message.side_effect = None
        fetch.return_value = (5, [(2, ("TEST", 100))])
        await fp.sync(self.app, self.cfg, keyboard)
        fetch.assert_called_with(self.cfg, (5, 1))
        self.assertEqual(self.db.execute("SELECT uid FROM fp_cursor").fetchone()[0], 2)

    @patch.dict(os.environ, {}, clear=True)
    async def test_disabled(self):
        await fp.poll(self.app, keyboard)
        self.assertIn("отключена", self.app.bot_data["mail_status"])
