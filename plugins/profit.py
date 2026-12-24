from core import money

API = 1


def render(store):
    n, total, cost = store.stats()
    if not n:
        return "Завершите первый заказ для расчёта маржи"
    return f"💰 Oxi Profit · за всё время\n\nСредний чек  {money(total // n)}\nРасходы  {money(cost)}\nПрибыль  {money(total - cost)}\nМаржа  {(total - cost) / total:.1%}"
