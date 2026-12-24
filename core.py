import importlib.util
import logging
import re
import sqlite3
from datetime import UTC, datetime
from pathlib import Path


def money(n):
    return f"{'-' if n < 0 else ''}{abs(n) // 100}.{abs(n) % 100:02} ₽"


def amount(s):
    if not re.fullmatch(r"[0-9]{1,9}([.,][0-9]{1,2})?", s):
        raise ValueError("Введите сумму в рублях, например 250,50")
    rub, _, kop = s.replace(",", ".").partition(".")
    return int(rub) * 100 + int(kop.ljust(2, "0"))


class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS profile(slot INTEGER PRIMARY KEY CHECK(slot=1), uid TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS reminders(order_id INTEGER PRIMARY KEY, due TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS orders(
          id INTEGER PRIMARY KEY, ref TEXT UNIQUE, title TEXT, price INTEGER, cost INTEGER,
          state TEXT DEFAULT 'new', created TEXT DEFAULT CURRENT_TIMESTAMP, closed TEXT);
        CREATE TABLE IF NOT EXISTS templates(id INTEGER PRIMARY KEY, body TEXT UNIQUE);
        CREATE TABLE IF NOT EXISTS settings(name TEXT PRIMARY KEY, enabled INTEGER);
        CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, at TEXT DEFAULT CURRENT_TIMESTAMP, body TEXT);
        """)

    def rows(self, sql, *params):
        return self.db.execute(sql, params).fetchall()

    def change(self, sql, params, event):
        with self.db:
            if not self.db.execute(sql, params).rowcount:
                raise ValueError("Запись уже изменена или удалена")
            self.db.execute("INSERT INTO events(body) VALUES(?)", (event,))

    def add(self, line):
        parts = [s.strip() for s in line.split("|")]
        if (
            len(parts) != 4
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", parts[0])
            or not 1 <= len(parts[1]) <= 80
        ):
            raise ValueError("Формат заказа: AB123 | Название | 500 | 350")
        ref, title, price, cost = parts
        if not amount(price):
            raise ValueError("Цена должна быть больше нуля")
        self.change(
            "INSERT INTO orders(ref,title,price,cost) VALUES(?,?,?,?)",
            (ref.upper(), title, amount(price), amount(cost)),
            f"Добавлен {ref}",
        )

    def transition(self, i, state):
        source = {"done": "new", "cancel": "new", "refund": "done"}[state]
        self.change(
            "UPDATE orders SET state=?,closed=CURRENT_TIMESTAMP WHERE id=? AND state=?",
            (state, i, source),
            f"Заказ №{i} → {state}",
        )

    def profile(self):
        rows = self.rows("SELECT uid FROM profile WHERE slot=1")
        return rows[0][0] if rows else None

    def link(self, uid):
        if not re.fullmatch(r"[1-9][0-9]{0,14}", uid):
            raise ValueError("Некорректный ID")
        self.change(
            "INSERT INTO profile VALUES(1,?)", (uid,), "Сохранена ссылка на профиль"
        )

    def remind(self, i, minutes):
        if minutes not in (15, 60, 1440):
            raise ValueError
        self.change(
            """INSERT OR REPLACE INTO reminders
        SELECT id,datetime('now',?) FROM orders WHERE id=? AND state='new'""",
            (f"+{minutes} minutes", i),
            f"Заказ №{i} · напомнить через {minutes} мин.",
        )

    def stats(self, days=0):
        return self.rows(
            """SELECT count(*), coalesce(sum(price),0),coalesce(sum(cost),0)
        FROM orders WHERE state='done' AND (?=0 OR closed>=datetime('now',?))""",
            days,
            f"-{days} days",
        )[0]

    def enabled(self, key):
        return bool(self.rows("SELECT 1 FROM settings WHERE name=? AND enabled=1", key))

    def enable(self, key, on):
        self.change(
            "INSERT OR REPLACE INTO settings VALUES(?,?)",
            (key, int(on)),
            f"{key} → {'вкл' if on else 'выкл'}",
        )

    def backup(self, directory):
        path = directory / datetime.now(UTC).strftime("oxi-%Y%m%d-%H%M%S-%f.sqlite")
        dest = sqlite3.connect(path)
        try:
            self.db.backup(dest)
        finally:
            dest.close()
        return path


class Plugins:
    def __init__(self, store, folder):
        self.store = store
        self.files = {
            p.stem: p
            for p in sorted(Path(folder).glob("*.py"))
            if re.fullmatch("[a-z][a-z0-9_]{0,30}", p.stem)
        }
        self.active = {}
        for key in self.files:
            if store.enabled(key):
                self.set(key, True, startup=True)

    def set(self, key, on, startup=False):
        if on:
            try:
                spec = importlib.util.spec_from_file_location(key, self.files[key])
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                if module.API != 1 or not callable(module.render):
                    raise TypeError
            except Exception:
                logging.getLogger(__name__).exception("Ошибка загрузки %s", key)
                self.store.enable(key, False)
                return False
            self.active[key] = module
        else:
            self.active.pop(key, None)
        if not startup:
            self.store.enable(key, on)
        return True

    def run(self, key):
        if key not in self.active:
            return "Сначала включите плагин"
        try:
            return str(self.active[key].render(self.store))[:3500] or "Нет данных"
        except Exception:
            logging.getLogger(__name__).exception("Ошибка плагина %s", key)
            return "Плагин завершился с ошибкой. Проверьте журнал хостинга."
