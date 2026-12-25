"""Receive FunPay notification mail without accessing the marketplace account."""

import asyncio
import email.policy
import imaplib
import os
import re
import ssl
import time
from dataclasses import dataclass
from email.parser import BytesParser
from html.parser import HTMLParser

from orders import money, parse


@dataclass(frozen=True)
class Config:
    host: str
    user: str
    folder: str

    @classmethod
    def load(cls):
        host = os.getenv("FP_IMAP_HOST", "").strip()
        user = os.getenv("FP_IMAP_USER", "").strip()
        folder = os.getenv("FP_IMAP_FOLDER", "FunPay")
        if not host or not user or not os.getenv("FP_IMAP_PASSWORD"):
            return None
        if not re.fullmatch(r"[a-zA-Z0-9_./-]+", folder):
            raise ValueError("FP_IMAP_FOLDER")
        return cls(host, user, folder)


class Visible(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)

    def handle_starttag(self, tag, attrs):
        href = dict(attrs).get("href") or ""
        if tag == "a" and href.startswith("https://funpay.com/orders/"):
            self.parts.append(href)


def extract(raw):
    msg = BytesParser(policy=email.policy.default).parsebytes(raw)
    senders = msg.get_all("From", [])
    if len(senders) != 1 or len(senders[0].addresses) != 1:
        return None
    domain = senders[0].addresses[0].domain.lower()
    if domain != "funpay.com" and not domain.endswith(".funpay.com"):
        return None
    part = msg.get_body(preferencelist=("plain", "html"))
    body = part.get_content() if part else ""
    if part and part.get_content_type() == "text/html":
        html = Visible()
        html.feed(body)
        body = " ".join(html.parts)
    text = f"{msg.get('Subject', '')}\n{body}"
    if not re.search(r"заказ|order|сообщени|message", text, re.IGNORECASE):
        return None
    codes = {
        c.upper()
        for c in re.findall(
            r"(?:#|funpay\.com/orders/)([a-zA-Z0-9]{4,24})\b",
            text,
            re.IGNORECASE | re.ASCII,
        )
    }
    if len(codes) != 1:
        return ("", 0)
    code = codes.pop()
    try:
        _, cents, _ = parse("Письмо " + text)
    except ValueError:
        cents = 0
    return code, cents


def checked(response):
    status, data = response
    if status != "OK":
        raise RuntimeError("IMAP")
    return data


def fetch(config, previous):
    with imaplib.IMAP4_SSL(
        config.host, 993, ssl_context=ssl.create_default_context(), timeout=15
    ) as box:
        box.login(config.user, os.environ["FP_IMAP_PASSWORD"])
        checked(box.select(config.folder, readonly=True))
        validity = int(box.response("UIDVALIDITY")[1][0])
        last = int(box.response("UIDNEXT")[1][0]) - 1
        if not previous or previous[0] != validity:
            return validity, [(last, None)]
        cursor = previous[1]
        if cursor >= last:
            return validity, []
        ids = checked(box.uid("search", None, "UID", f"{cursor + 1}:{last}"))[0].split()
        batch = []
        for uid in ids[:15]:
            rows = checked(box.uid("fetch", uid, "(BODY.PEEK[]<0.262145>)"))
            raw = next((item[1] for item in rows if isinstance(item, tuple)), b"")
            event = None
            if raw and len(raw) <= 262144:
                try:
                    event = extract(raw)
                except (
                    ValueError,
                    LookupError,
                    TypeError,
                    AttributeError,
                    RecursionError,
                ):
                    pass
            batch.append((int(uid), event))
        return validity, batch


def prepare(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS fp_cursor(source TEXT PRIMARY KEY,epoch INTEGER,uid INTEGER);
        CREATE TABLE IF NOT EXISTS fp_drafts(code TEXT PRIMARY KEY,cents INTEGER);
    """)


async def sync(app, config, keyboard):
    data = app.bot_data
    db = data["db"]
    source = repr((config.host, config.user, config.folder, data["owner"]))
    row = db.execute(
        "SELECT epoch,uid FROM fp_cursor WHERE source=?", (source,)
    ).fetchone()
    epoch, batch = await asyncio.to_thread(fetch, config, tuple(row) if row else None)
    for uid, event in batch:
        if event:
            code, cents = event
            rows = [[("Меню", "home")]]
            text = "📩 Уведомление FunPay. Проверьте сообщения и заказы на сайте."
            if code:
                text = f"📩 FunPay · #{code}\nhttps://funpay.com/orders/{code}/\nСверьте заказ и оплату на сайте."
                if db.execute("SELECT 1 FROM orders WHERE code=?", (code,)).fetchone():
                    rows.insert(0, [("Открыть в журнале", "show:" + code)])
                elif cents:
                    with db:
                        db.execute(
                            "INSERT OR REPLACE INTO fp_drafts VALUES(?,?)",
                            (code, cents),
                        )
                    text += "\nСумма из письма · " + money(cents)
                    rows.insert(0, [("Сохранить в журнал", f"mailadd:{code}:{cents}")])
                else:
                    text += f"\nДля записи отправьте {code} СУММА НАЗВАНИЕ"
            await app.bot.send_message(
                data["owner"],
                text,
                reply_markup=keyboard(rows),
                disable_web_page_preview=True,
            )
        with db:
            db.execute(
                "INSERT OR REPLACE INTO fp_cursor VALUES(?,?,?)", (source, epoch, uid)
            )
    data["mail_status"] = time.strftime(
        "Последняя проверка %d.%m %H:%M UTC", time.gmtime()
    )


async def poll(app, keyboard):
    data = app.bot_data
    while True:
        try:
            config = Config.load()
            if not config:
                data["mail_status"] = (
                    "Почта отключена. Задайте FP_IMAP_HOST, FP_IMAP_USER и FP_IMAP_PASSWORD на хостинге."
                )
                return
            await sync(app, config, keyboard)
        except Exception as exc:  # noqa: BLE001 - keep the background poller alive
            # Do not log server responses, which may contain personal data.
            data["mail_status"] = (
                f"Ошибка проверки ({type(exc).__name__}). Проверьте IMAP, папку и подключение к Telegram. Повтор через минуту."
            )
        await asyncio.sleep(60)
