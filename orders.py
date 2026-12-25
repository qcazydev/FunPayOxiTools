import re
import sqlite3
from pathlib import Path

STATES = {"new": "Новый", "work": "В работе", "done": "Завершён", "cancel": "Отменён"}


def connect(path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE IF NOT EXISTS orders(
            code TEXT PRIMARY KEY, cents INTEGER NOT NULL, title TEXT NOT NULL,
            state TEXT NOT NULL DEFAULT 'new', due INTEGER,
            created TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS replies(
            id INTEGER PRIMARY KEY AUTOINCREMENT, body TEXT UNIQUE NOT NULL);
    """)
    return db


def money(n):
    return f"{n // 100},{n % 100:02d} ₽"


def parse(text):
    manual = re.fullmatch(
        r"#?([a-zA-Z0-9]{4,24})\s+([0-9]{1,9}(?:[.,][0-9]{1,2})?)\s+(.{1,160})", text
    )
    if manual and not re.search(r"₽|\bруб|\bRUB", text, re.IGNORECASE):
        code, amount, title = manual.groups()
    else:
        codes = re.findall(
            r"(?:#|funpay\.com/orders/)([a-zA-Z0-9]{4,24})\b", text, re.IGNORECASE
        )
        amounts = re.findall(
            r"(?<![\d.,+-])(\d{1,3}(?:[ \xa0\u202f]\d{3})+|\d{1,9})(?:([.,]\d{1,2}))?\s*(?:₽|руб|RUB)",
            text,
            re.IGNORECASE,
        )
        if len({c.upper() for c in codes}) != 1 or len(amounts) != 1:
            raise ValueError
        code, title = codes[0], "Из уведомления"
        amount = "".join("".join(amounts[0]).split())
    whole, _, frac = amount.replace(",", ".").partition(".")
    cents = int(whole) * 100 + int(frac.ljust(2, "0"))
    if not 0 < cents < 10**11 or not title.strip():
        raise ValueError
    return code.upper(), cents, title.strip()


def add(db, draft):
    with db:
        return db.execute(
            "INSERT OR IGNORE INTO orders(code,cents,title) VALUES(?,?,?)", draft
        ).rowcount


def change(db, code, state):
    if state not in STATES:
        raise ValueError
    with db:
        db.execute(
            """UPDATE orders SET state=?, due=CASE WHEN ? IN ('done','cancel')
                      THEN NULL ELSE due END WHERE code=?""",
            (state, state, code),
        )


def summary(db):
    rows = {
        r[0]: r[1:]
        for r in db.execute(
            "SELECT state,count(*),sum(cents) FROM orders GROUP BY state"
        )
    }
    lines = [f"{label} · {rows.get(k, (0, 0))[0]}" for k, label in STATES.items()]
    return "\n".join(lines) + "\n\nЗавершено на " + money(rows.get("done", (0, 0))[1])
