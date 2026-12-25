import asyncio
import logging
import os
import secrets
import time

from telegram import InlineKeyboardButton as Button
from telegram import InlineKeyboardMarkup, Update
from telegram.error import TelegramError
from telegram.ext import Application, CallbackQueryHandler, MessageHandler, filters

import funpay_mail
from orders import STATES, add, change, connect, money, parse, summary

MENU = [
    [("📩 FunPay", "mail")],
    [("➕ Добавить", "add"), ("📋 Активные", "active:0")],
    [("Все заказы", "all:0"), ("📊 Итоги", "stats")],
    [("💬 Шаблоны", "templates"), ("Помощь", "help")],
]
HOME = [("‹ Меню", "home")]
PROMPT = (
    "Пришлите номер, сумму в рублях и название одной строкой\n"
    "AB12CD34 499,90 Подписка\n\n"
    "Или перешлите текст с одним #номером и суммой в ₽. Проверьте оплату на FunPay."
)


def keyboard(rows):
    return InlineKeyboardMarkup(
        [[Button(label, callback_data=data) for label, data in row] for row in rows]
    )


def card(db, code):
    row = db.execute("SELECT * FROM orders WHERE code=?", (code,)).fetchone()
    if not row:
        return "Заказ не найден", [HOME]
    text = (
        f"#{code} · {STATES[row['state']]}\n{row['title']}\n{money(row['cents'])}"
        f"\nДобавлен {row['created']} UTC\nhttps://funpay.com/orders/{code}/"
    )
    rows = [
        [
            (label, f"set:{code}:{key}")
            for key, label in STATES.items()
            if key != row["state"]
        ]
    ]
    if row["state"] in ("new", "work"):
        rows.append([("⏰ 15 мин", f"alarm:{code}:15"), ("1 час", f"alarm:{code}:60")])
        if row["due"]:
            text += time.strftime(
                "\nНапоминание %d.%m %H:%M UTC", time.gmtime(row["due"])
            )
            rows.append([("Снять напоминание", f"alarm:{code}:0")])
    rows.extend([[("Ответы", "templates"), ("Активные", "active:0")], HOME])
    return text, rows


def listing(db, mode, page):
    where = "WHERE state IN ('new','work')" if mode == "active" else ""
    items = db.execute(
        f"SELECT * FROM orders {where} ORDER BY rowid DESC LIMIT 9 OFFSET ?",
        (page * 8,),
    ).fetchall()
    rows = [
        [
            (
                f"#{r['code']} · {money(r['cents'])} · {STATES[r['state']]}",
                "show:" + r["code"],
            )
        ]
        for r in items[:8]
    ]
    nav = []
    if page:
        nav.append(("Назад", f"{mode}:{page - 1}"))
    if len(items) > 8:
        nav.append(("Дальше", f"{mode}:{page + 1}"))
    if nav:
        rows.append(nav)
    return ("Выберите заказ" if items else "Здесь пока нет заказов"), rows + [HOME]


def screen(db, user, action, text=None):
    cmd, *args = action.split(":")
    if cmd == "input":
        if user.get("writing"):
            if not 1 <= len(text) <= 800:
                return "Введите от 1 до 800 символов", [HOME]
            with db:
                db.execute("INSERT OR IGNORE INTO replies(body) VALUES(?)", (text,))
            cmd = "templates"
        elif text.startswith("#") and text[1:].isalnum() and len(text) <= 25:
            return card(db, text[1:].upper())
        else:
            try:
                draft = parse(text)
            except ValueError:
                return PROMPT, [HOME]
            key = secrets.token_hex(6)
            user["draft"] = (key, draft)
            code, cents, title = draft
            return (
                (
                    f"Сохранить в журнал?\n#{code} · {money(cents)}\n{title}\n"
                    "Оплата не проверена."
                ),
                [[("Сохранить", "save:" + key)], HOME],
            )
    user.pop("writing", None)
    if cmd == "mailadd":
        code, cents = args
        if not db.execute(
            "SELECT 1 FROM fp_drafts WHERE code=? AND cents=?", (code, cents)
        ).fetchone():
            return "Черновик устарел.", [HOME]
        add(db, (code, int(cents), "Из письма FunPay"))
        with db:
            db.execute("DELETE FROM fp_drafts WHERE code=?", (code,))
        return card(db, code)
    if cmd == "save":
        key, draft = user.get("draft", (None, None))
        if key != args[0]:
            return "Черновик устарел. Повторите ввод.", [HOME]
        added = add(db, draft)
        user.pop("draft")
        body, rows = card(db, draft[0])
        return (
            "Сохранено\n"
            if added
            else "Уже есть в журнале. Данные сохранены без изменений.\n"
        ) + body, rows
    if cmd == "add":
        return PROMPT, [HOME]
    if cmd in ("all", "active"):
        return listing(db, cmd, int(args[0]))
    if cmd == "stats":
        return "За всё время\n\n" + summary(db), [HOME]
    if cmd in ("set", "alarm", "show"):
        code = args[0]
        if cmd == "set":
            change(db, code, args[1])
        elif cmd == "alarm":
            minutes = int(args[1])
            with db:
                db.execute(
                    "UPDATE orders SET due=? WHERE code=? AND state IN ('new','work')",
                    (int(time.time()) + 60 * minutes if minutes else None, code),
                )
        return card(db, code)
    if cmd == "templates":
        items = db.execute("SELECT * FROM replies ORDER BY id DESC").fetchall()
        rows = [[(r["body"][:38], f"reply:{r['id']}")] for r in items]
        if len(items) < 20:
            rows.append([("Добавить шаблон", "write")])
        return "Ответы для копирования в чат FunPay · до 20 шаблонов", rows + [HOME]
    if cmd == "write":
        user["writing"] = True
        return "Отправьте текст ответа. Отмена через /start", [HOME]
    if cmd == "reply":
        row = db.execute("SELECT body FROM replies WHERE id=?", (args[0],)).fetchone()
        if row:
            return row[0], [
                [("Удалить", "remove:" + args[0]), ("К списку", "templates")],
                HOME,
            ]
    if cmd == "remove":
        with db:
            db.execute("DELETE FROM replies WHERE id=?", (args[0],))
        return screen(db, user, "templates")
    if cmd == "help":
        return (
            PROMPT + "\n\nПоиск по #AB12CD34. Статусы меняются только в вашем журнале. "
            "Напоминания приходят сюда. Не отправляйте пароли.",
            [HOME],
        )
    user.clear()
    return "FunpayOxiBot · журнал продавца\n\n" + summary(db), MENU


async def handle(update: Update, context):
    q = update.callback_query
    chat = update.effective_chat
    owner = context.bot_data["owner"]
    if (
        not chat
        or chat.type != "private"
        or chat.id != owner
        or update.effective_user.id != owner
    ):
        if q:
            await q.answer()
        return
    if q:
        try:
            await q.answer()
        except TelegramError:
            return
    msg = update.effective_message
    text = (msg.text or msg.caption or "").strip()
    action = (
        q.data
        if q
        else {
            "/start": "home",
            "/funpay": "mail",
            "/help": "help",
            "/orders": "all:0",
            "/stats": "stats",
            "/add": "add",
        }.get(text, "input")
    )
    if action == "mail":
        context.user_data.pop("writing", None)
        body = "FunPay · уведомления по почте\n" + context.bot_data.get(
            "mail_status", "Подключение…"
        )
        rows = [HOME]
    else:
        body, rows = screen(context.bot_data["db"], context.user_data, action, text)
    opts = {"reply_markup": keyboard(rows), "disable_web_page_preview": True}
    if q:
        if msg.text != body or msg.reply_markup != opts["reply_markup"]:
            await q.edit_message_text(body, **opts)
    else:
        await msg.reply_text(body, **opts)


async def notify(bot, db, owner):
    due = db.execute(
        "SELECT code,due FROM orders WHERE due<=?", (int(time.time()),)
    ).fetchall()
    for code, deadline in due:
        try:
            await bot.send_message(
                owner,
                f"⏰ Проверьте заказ #{code}",
                reply_markup=keyboard([[("Открыть", "show:" + code)]]),
            )
        except TelegramError:
            continue
        with db:
            db.execute(
                "UPDATE orders SET due=NULL WHERE code=? AND due=?", (code, deadline)
            )


async def reminders(app):
    while True:
        await asyncio.sleep(20)
        await notify(app.bot, app.bot_data["db"], app.bot_data["owner"])


async def startup(app):
    await app.bot.set_my_commands(
        [
            ("start", "Меню"),
            ("funpay", "Состояние почты"),
            ("add", "Добавить"),
            ("orders", "Заказы"),
            ("stats", "Статистика"),
            ("help", "Помощь"),
        ]
    )
    funpay_mail.prepare(app.bot_data["db"])
    app.bot_data["mail_task"] = asyncio.create_task(funpay_mail.poll(app, keyboard))
    app.bot_data["task"] = asyncio.create_task(reminders(app))


async def shutdown(app):
    for name in ("task", "mail_task"):
        task = app.bot_data.get(name)
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    app.bot_data["db"].close()


def build(token, owner, path):
    app = (
        Application.builder()
        .token(token)
        .post_init(startup)
        .post_shutdown(shutdown)
        .build()
    )
    app.bot_data.update(owner=owner, db=connect(path))
    app.add_handler(CallbackQueryHandler(handle))
    app.add_handler(MessageHandler(filters.UpdateType.MESSAGE, handle))
    return app


if __name__ == "__main__":
    logging.getLogger("httpx").setLevel(logging.WARNING)
    token = os.getenv("BOT_TOKEN", "").strip()
    owner = os.getenv("OWNER_ID", "").strip()
    if not token or not owner.isdecimal() or int(owner) < 1:
        raise SystemExit("Задайте BOT_TOKEN и числовой OWNER_ID")
    build(
        token, int(owner), os.getenv("DATABASE_PATH", "/app/data/oxi.db")
    ).run_polling(allowed_updates=["message", "callback_query"])
