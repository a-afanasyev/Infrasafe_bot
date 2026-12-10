"""Контрольные сигналы по материалам (5.2, H2) — подсказка менеджеру, не обвинение.

По принятым за период заявкам и их себестоимости (G3):
- «без материалов в материалоёмкой категории»: в категории ≥ MIN_SAMPLE заявок и хотя бы
  в половине есть материалы, а в этой нет (и это не «решено без выезда»);
- «расход выше типичного»: дороже медианы своей категории в ABOVE_FACTOR раз и больше
  (медиана — по ≥ MIN_SAMPLE заявкам с материалами).
Доли отходов и списаний без фото по исполнителям считает сервис учёта.
"""
from __future__ import annotations

import statistics
from collections import defaultdict
from decimal import Decimal

from uk_management_bot.services.request_analytics.executors import AcceptedRequest
from uk_management_bot.utils.categories import resolve_category_key

MIN_SAMPLE = 5
INTENSIVE_SHARE = Decimal("0.5")
ABOVE_FACTOR = 3
MAX_ROWS = 200


def category_signals(rows: list[AcceptedRequest], costs: dict[str, Decimal]) -> dict[str, list[dict]]:
    by_category: dict[str, list[AcceptedRequest]] = defaultdict(list)
    for row in rows:
        by_category[resolve_category_key(row.category)].append(row)
    without, above = [], []
    for category, items in sorted(by_category.items()):
        priced = sorted(costs[r.request_number] for r in items if costs.get(r.request_number, 0) > 0)
        if len(items) >= MIN_SAMPLE and len(priced) >= INTENSIVE_SHARE * len(items):
            without += [{"request_number": r.request_number, "category": category, "executor": r.executor_name,
                         "share": round(len(priced) / len(items), 2)}
                        for r in items if costs.get(r.request_number, 0) <= 0 and not r.no_visit]
        if len(priced) >= MIN_SAMPLE:
            typical = statistics.median(priced)
            above += [{"request_number": r.request_number, "category": category, "executor": r.executor_name,
                       "amount": str(costs[r.request_number]), "typical": str(typical)}
                      for r in items if costs.get(r.request_number, 0) >= ABOVE_FACTOR * typical]
    above.sort(key=lambda s: -Decimal(s["amount"]) / Decimal(s["typical"]))  # typical > 0: медиана положительных
    return {"no_materials": without[:MAX_ROWS], "above_typical": above[:MAX_ROWS]}

