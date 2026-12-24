from core import money

API = 1


def render(store):
    rows = store.rows(
        "SELECT title,count(*),sum(price-cost) FROM orders WHERE state='done' GROUP BY title ORDER BY 3 DESC LIMIT 10"
    )
    return "🏆 По прибыли за всё время\n\n" + (
        "\n".join(f"{name} × {n} · {money(net)}" for name, n, net in rows)
        or "Нет завершённых заказов"
    )
