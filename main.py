import asyncio
import contextlib
import logging
import os
import re
import sqlite3
from pathlib import Path

from aiogram import Bot, Dispatcher, F
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from dotenv import load_dotenv

from core import Plugins, Store, money

ROOT = Path(__file__).resolve().parent
states = {
    "new": "🟡 Новый",
    "cancel": "Отменён",
    "done": "✅ Выполнен",
    "refund": "Возврат",
}
home = [("‹ Главное меню", "home")]


def keyboard(rows):
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=t, url=d)
                if d.startswith("https://funpay.com/")
                else InlineKeyboardButton(text=t, callback_data=d)
                for t, d in row
            ]
            for row in rows
        ]
    )


class Menu:
    def __init__(self, store, folder, directory):
        self.s = store
        self.plugins = Plugins(store, folder)
        self.directory = directory
        self.pending = None
        self.search = ""
        store.db.create_function("fold", 1, str.casefold)

    def page(self, action, line=None):
        s = self.s
        p = self.plugins
        notice = ""
        mode, self.pending = self.pending, None
        if (
            line
            and line.strip()
            and line.split()[0].split("@")[0]
            in (
                "/start",
                "/account",
                "/orders",
                "/stats",
            )
        ):
            action = {
                "/start": "home",
                "/account": "account",
                "/orders": "orders",
                "/stats": "stats",
            }[line.split()[0].split("@")[0]]
        if line is not None and mode and not line.startswith("/"):
            try:
                if mode == "connect":
                    match = re.fullmatch(
                        r"(?:https://funpay\.com/(?:[a-z]{2}/)?users/)?([1-9][0-9]{0,14})/?",
                        line.strip(),
                    )
                    if not match:
                        raise ValueError(
                            "Нужен числовой ID или ссылка вида https://funpay.com/users/12345/"
                        )
                    uid = match[1]
                    return (
                        f"Проверьте профиль №{uid} перед сохранением.\n\nЭто ссылка для быстрого перехода. Владение аккаунтом не проверяется. Заказы остаются локальными.",
                        keyboard(
                            [
                                [
                                    (
                                        "Открыть профиль ↗",
                                        f"https://funpay.com/users/{uid}/",
                                    )
                                ],
                                [("Сохранить профиль", "link:" + uid)],
                                [("Ввести заново", "connect")],
                                home,
                            ]
                        ),
                    )
                if mode == "search":
                    if not 1 <= len(line.strip()) <= 80:
                        raise ValueError("Введите от 1 до 80 символов")
                    self.search = line.strip()
                    return self.page("found")
                if mode == "add":
                    s.add(line)
                else:
                    if not 1 <= len(line) <= 500:
                        raise ValueError("Шаблон должен содержать от 1 до 500 символов")
                    s.change(
                        "INSERT INTO templates(body) VALUES(?)",
                        (line,),
                        "Добавлен шаблон",
                    )
                notice = "✅ Сохранено\n\n"
                action = "orders" if mode == "add" else "templates"
            except (ValueError, sqlite3.IntegrityError) as e:
                notice = (
                    str(e) if isinstance(e, ValueError) else "Такая запись уже есть"
                ) + "\n\n"
                action = mode
        key, _, arg = action.partition(":")
        rows = []
        if key in ("account", "connect", "link", "unlink", "forget"):
            if key == "link":
                if s.profile():
                    raise ValueError
                s.link(arg)
            if key == "forget":
                s.change(
                    "DELETE FROM profile WHERE uid=?",
                    (arg,),
                    "Ссылка на профиль удалена",
                )
            uid = s.profile()
            if key == "unlink" and uid:
                text = "Удалить ссылку на профиль? Заказы, шаблоны и отчёты сохранятся."
                rows = [[("Да, отвязать", "forget:" + uid)], [("Отмена", "account")]]
            elif uid:
                text = f"👤 Профиль FunPay · №{uid}\n\nСохранена публичная ссылка. Авторизации и синхронизации с площадкой нет."
                rows = [
                    [("Открыть профиль ↗", f"https://funpay.com/users/{uid}/")],
                    [("Отвязать профиль", "unlink")],
                ]
            else:
                self.pending = "connect"
                text = "🔗 Подключить аккаунт · публичный профиль\n\nОткройте свой профиль на FunPay и пришлите ссылку или числовой ID из адреса.\n\nПример: https://funpay.com/users/12345/\n\nБот сохранит только ссылку. Заказы вводятся вручную. Не отправляйте пароль, cookie или коды."
                rows = [[("Перейти на FunPay ↗", "https://funpay.com/")]]
        elif key == "search":
            self.pending = "search"
            text = "Введите номер заказа или часть названия товара."
        elif key in ("add", "write"):
            self.pending = key
            text = (
                "Пришлите заказ одной строкой\nНомер | Товар | Цена | Все расходы\n\nAB123 | Настройка | 500 | 120,50"
                if key == "add"
                else "Пришлите текст до 500 символов. В черновиках из заказа подставятся {номер}, {товар} и {цена}."
            )
        elif key in ("orders", "templates", "found") or key.startswith("filter_"):
            offset = int(arg or 0)
            orders = key != "templates"
            query = (
                "SELECT id,ref,title,state FROM orders"
                if orders
                else "SELECT id,body FROM templates"
            )
            params = ()
            text = (
                "📦 Заказы · ручной учёт"
                if orders
                else "💬 Шаблоны · выберите для просмотра"
            )
            if key == "found":
                if not self.search:
                    return self.page("search")
                query += " WHERE instr(fold(title),?) OR instr(fold(ref),?)"
                params = (self.search.casefold(),) * 2
                text = f"🔎 Поиск · {self.search}"
            elif key.startswith("filter_"):
                state = key.removeprefix("filter_")
                query += " WHERE state=?"
                params = (state,)
                text = "📦 " + states[state]
            items = s.rows(
                query + " ORDER BY id DESC LIMIT 9 OFFSET ?", *params, offset
            )
            if orders:
                rows = [
                    [("＋ Заказ", "add"), ("🔎 Поиск", "search")],
                    [("В работе", "filter_new"), ("Выполнены", "filter_done")],
                    [("Отменены", "filter_cancel"), ("Возвраты", "filter_refund")],
                ]
                if key != "orders":
                    rows.append([("Все заказы", "orders")])
            else:
                rows = [[("＋ Шаблон", "write")]]
            if not items:
                text += "\n\nПока нет записей."
            for i, *fields in items[:8]:
                if orders:
                    ref, title, state = fields
                    rows.append(
                        [(f"{states[state]} · {ref} · {title[:22]}", f"order:{i}")]
                    )
                else:
                    rows.append([(fields[0][:40], f"template:{i}")])
            nav = []
            if offset:
                nav.append(("‹ Назад", f"{key}:{offset - 8}"))
            if len(items) > 8:
                nav.append(("Далее ›", f"{key}:{offset + 8}"))
            if nav:
                rows.append(nav)
        elif key == "reply":
            order, _, offset = arg.partition(":")
            offset = int(offset or 0)
            items = s.rows(
                "SELECT id,body FROM templates ORDER BY id DESC LIMIT 9 OFFSET ?",
                offset,
            )
            text = (
                "Выберите шаблон для черновика"
                if items
                else "Добавьте шаблон в разделе «Шаблоны»."
            )
            rows = [[(body[:35], f"draft:{order}:{tid}")] for tid, body in items[:8]]
            if offset:
                rows.append([("‹ Назад", f"reply:{order}:{offset - 8}")])
            if len(items) > 8:
                rows.append([("Далее ›", f"reply:{order}:{offset + 8}")])
            rows.append([("‹ Заказ", "order:" + order)])
        elif key == "draft":
            order, tid = arg.split(":")
            ref, title, price, body = s.rows(
                "SELECT ref,title,price,body FROM orders,templates WHERE orders.id=? AND templates.id=?",
                order,
                tid,
            )[0]
            values = {"номер": ref, "товар": title, "цена": money(price)}
            text = re.sub(r"\{(номер|товар|цена)\}", lambda m: values[m[1]], body)
            if len(text) > 4000:
                text = "Слишком длинный ответ. Сократите шаблон."
            rows = [
                [("Другой шаблон", "reply:" + order), ("‹ Заказ", "order:" + order)]
            ]
        elif key == "template":
            result = s.rows("SELECT body FROM templates WHERE id=?", arg)
            text = result[0][0] if result else "Шаблон удалён"
            rows = [[("Удалить", f"delete:{arg}")], [("‹ Шаблоны", "templates")]]
        elif key == "delete":
            s.change("DELETE FROM templates WHERE id=?", (arg,), "Удалён шаблон")
            return self.page("templates")
        elif key == "alarm":
            order, minutes = arg.split(":")
            if minutes == "0":
                s.change(
                    "DELETE FROM reminders WHERE order_id=?",
                    (order,),
                    "Напоминание удалено",
                )
            else:
                s.remind(int(order), int(minutes))
            return self.page("order:" + order)
        elif key in ("order", "done", "cancel", "refund"):
            i = int(arg)
            if key != "order":
                s.transition(i, key)
            ref, title, price, cost, state = s.rows(
                "SELECT ref,title,price,cost,state FROM orders WHERE id=?", i
            )[0]
            text = f"{states[state]} · {ref}\n{title}\n\nЦена  {money(price)}\nРасходы  {money(cost)}\nРазница  {money(price - cost)}"
            if state == "new":
                rows.append(
                    [("Выполнен", f"done:{i}"), ("Отменить заказ", f"cancel:{i}")]
                )
                due = s.rows("SELECT due FROM reminders WHERE order_id=?", i)
                if due:
                    text += f"\n🔔 Напомнить в {due[0][0]} UTC"
                    rows.append([("Убрать напоминание", f"alarm:{i}:0")])
                rows.append(
                    [
                        ("🔔 15 мин", f"alarm:{i}:15"),
                        ("1 час", f"alarm:{i}:60"),
                        ("Сутки", f"alarm:{i}:1440"),
                    ]
                )
            rows.append([("💬 Черновик ответа", f"reply:{i}")])
            if state == "done":
                rows.append([("Оформить возврат в учёте", f"refund:{i}")])
            rows.append([("‹ Заказы", "orders")])
        elif key == "stats":
            days = int(arg or 0)
            n, total, cost = s.stats(days)
            period = f"последние {days} сут." if days else "всё время"
            text = f"📊 {period}\n\nВыполнено  {n}\nВыручка  {money(total)}\nРасходы  {money(cost)}\nПрибыль  {money(total - cost)}"
            rows = [
                [
                    ("24 ч", "stats:1"),
                    ("7 дней", "stats:7"),
                    ("30 дней", "stats:30"),
                    ("Всё", "stats"),
                ]
            ]
        elif key in ("plugins", "on", "off"):
            if key != "plugins" and arg in p.files and not p.set(arg, key == "on"):
                notice = "Ошибка загрузки. Проверьте логи.\n"
            text = "🧩 Плагины · API 1\nСлева запуск, справа управление"
            for name in p.files:
                active = name in p.active
                rows.append(
                    [
                        (("🟢 " if active else "⚪ ") + name, "run:" + name),
                        (
                            "Выключить" if active else "Включить",
                            ("off:" if active else "on:") + name,
                        ),
                    ]
                )
        elif key == "run":
            text = p.run(arg)
            rows = [[("‹ Плагины", "plugins")]]
        elif key == "log":
            text = "📋 Журнал · UTC\n" + "\n".join(
                f"{at}  {body}"
                for at, body in s.rows(
                    "SELECT at,body FROM events ORDER BY id DESC LIMIT 15"
                )
            )
        elif key == "backup":
            text = "✅ Копия на хостинге\ndata/" + s.backup(self.directory).name
        else:
            n, total, cost = s.stats(1)
            count = s.rows("SELECT count(*) FROM orders WHERE state='new'")[0][0]
            uid = s.profile()
            profile = (
                f"Профиль №{uid} · без синхронизации"
                if uid
                else "Профиль не привязан · ввод заказов вручную"
            )
            text = f"⚡ FunPay OxiTools 0.2.0 · локальный учёт\n\nВ работе  {count}\nЗа 24 ч выполнено  {n}\nВыручка  {money(total)}\nПрибыль  {money(total - cost)}\n\n{profile}"
            return text, keyboard(
                [
                    [
                        ("👤 Мой профиль", "account")
                        if uid
                        else ("🔗 Подключить аккаунт", "connect")
                    ],
                    [("＋ Заказ", "add"), ("📦 Заказы", "orders")],
                    [("📊 Отчёты", "stats"), ("💬 Шаблоны", "templates")],
                    [("🧩 Плагины", "plugins"), ("📋 Журнал", "log")],
                    [("Создать копию базы", "backup")],
                ]
            )
        return notice + text, keyboard(rows + [home])


def dispatcher(owner, menu):
    dp = Dispatcher()

    @dp.message(F.chat.type == "private", F.from_user.id == owner, F.text)
    async def message(m):
        text, kb = menu.page("home", m.text.strip())
        await m.answer(text, reply_markup=kb)

    @dp.callback_query(
        F.message.chat.type == "private", F.from_user.id == owner, F.data
    )
    async def click(q):
        try:
            text, kb = menu.page(q.data)
        except (ValueError, IndexError, KeyError):
            return await q.answer("Данные изменились. Откройте /start", show_alert=True)
        await q.answer()
        try:
            await q.message.edit_text(text, reply_markup=kb)
        except TelegramBadRequest as exc:
            if "message is not modified" not in exc.message:
                raise

    return dp


async def notify_due(bot, owner, store):
    with store.db:
        store.db.execute(
            "DELETE FROM reminders WHERE order_id NOT IN (SELECT id FROM orders WHERE state='new')"
        )
    for (
        i,
        ref,
        title,
        due,
    ) in store.rows("""SELECT id,ref,title,due FROM reminders JOIN orders ON id=order_id
            WHERE due<=CURRENT_TIMESTAMP AND state='new' ORDER BY due LIMIT 10"""):
        if not store.rows(
            "SELECT 1 FROM reminders JOIN orders ON id=order_id WHERE id=? AND due=? AND state='new'",
            i,
            due,
        ):
            continue
        await bot.send_message(
            owner,
            f"🔔 В работе · {ref}\n{title}",
            reply_markup=keyboard([[("Открыть заказ", f"order:{i}")]]),
        )
        with store.db:
            store.db.execute(
                "DELETE FROM reminders WHERE order_id=? AND due=?", (i, due)
            )


async def notifications(bot, owner, menu):
    s = menu.s
    if not s.enabled("welcome:0.2") and not s.profile():
        text, kb = menu.page("home")
        try:
            await bot.send_message(owner, text, reply_markup=kb)
        except TelegramAPIError:
            logging.getLogger(__name__).info("Откройте личный чат и отправьте /start")
        else:
            s.enable("welcome:0.2", True)
    while True:
        try:
            await notify_due(bot, owner, s)
        except (TelegramAPIError, sqlite3.Error):
            logging.getLogger(__name__).warning(
                "Не удалось отправить напоминание. Повтор через минуту."
            )
        await asyncio.sleep(60)


async def main():
    load_dotenv(ROOT / ".env")
    token = os.getenv("BOT_TOKEN", "").strip()
    owner = os.getenv("OWNER_ID", "").strip()
    if not token or not owner.isdecimal() or int(owner) < 1:
        raise SystemExit("Задайте BOT_TOKEN и числовой OWNER_ID в .env или на хостинге")
    data = Path(os.getenv("OXI_DATA_DIR") or ROOT / "data")
    data.mkdir(mode=0o700, parents=True, exist_ok=True)
    store = Store(data / "oxi.sqlite")
    try:
        menu = Menu(store, ROOT / "plugins", data)
        dp = dispatcher(int(owner), menu)
        async with Bot(token) as bot:
            alerts = asyncio.create_task(notifications(bot, int(owner), menu))
            try:
                await dp.start_polling(
                    bot,
                    handle_as_tasks=False,
                    close_bot_session=False,
                    allowed_updates=dp.resolve_used_update_types(),
                )
            finally:
                alerts.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await alerts
    finally:
        store.db.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
