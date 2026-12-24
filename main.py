import asyncio
import logging
import os
import sqlite3
from pathlib import Path

from aiogram import Bot, Dispatcher, F
from aiogram.exceptions import TelegramBadRequest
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
            [InlineKeyboardButton(text=t, callback_data=d) for t, d in row]
            for row in rows
        ]
    )


class Menu:
    def __init__(self, store, folder, directory):
        self.s = store
        self.plugins = Plugins(store, folder)
        self.directory = directory
        self.pending = None

    def page(self, action, line=None):
        s = self.s
        p = self.plugins
        notice = ""
        mode, self.pending = self.pending, None
        if line is not None and mode and not line.startswith("/"):
            try:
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
        if key in ("add", "write"):
            self.pending = key
            text = (
                "Пришлите заказ одной строкой\nНомер | Товар | Цена | Все расходы\n\nAB123 | Настройка | 500 | 120,50"
                if key == "add"
                else "Пришлите текст шаблона до 500 символов"
            )
        elif key in ("orders", "templates"):
            offset = int(arg or 0)
            orders = key == "orders"
            query = (
                "SELECT id,ref,title,state FROM orders"
                if orders
                else "SELECT id,body FROM templates"
            )
            items = s.rows(query + " ORDER BY id DESC LIMIT 9 OFFSET ?", offset)
            text = (
                "📦 Заказы · ручной учёт"
                if orders
                else "💬 Шаблоны · нажмите для просмотра и копирования"
            )
            rows = [[("＋ Заказ", "add") if orders else ("＋ Шаблон", "write")]]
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
        elif key == "template":
            result = s.rows("SELECT body FROM templates WHERE id=?", arg)
            text = result[0][0] if result else "Шаблон удалён"
            rows = [[("Удалить", f"delete:{arg}")], [("‹ Шаблоны", "templates")]]
        elif key == "delete":
            s.change("DELETE FROM templates WHERE id=?", (arg,), "Удалён шаблон")
            return self.page("templates")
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
            text = f"⚡ FunPay OxiTools 0.1.0 · локальный учёт\n\nВ работе  {count}\nЗа 24 ч выполнено  {n}\nВыручка  {money(total)}\nПрибыль  {money(total - cost)}\n\nFunPay не подключён"
            return text, keyboard(
                [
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
        dp = dispatcher(int(owner), Menu(store, ROOT / "plugins", data))
        await dp.start_polling(
            Bot(token),
            handle_as_tasks=False,
            allowed_updates=dp.resolve_used_update_types(),
        )
    finally:
        store.db.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
