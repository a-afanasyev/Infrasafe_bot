"""Сигналы H2 (5.2) по категориям: материалоёмкая категория без материалов, расход выше типичного."""
from decimal import Decimal

from uk_management_bot.services.request_analytics.executors import AcceptedRequest
from uk_management_bot.services.request_analytics.material_signals import category_signals


def _r(number: str, category: str = "plumbing", no_visit: bool = False) -> AcceptedRequest:
    return AcceptedRequest(number, 1, "Мастер", category, "normal", None, None, None, None, None, None, None,
                           None, None, None, True, None, None, None, None, None, no_visit)


def test_category_signals():
    rows = [_r(str(i)) for i in range(6)] + [_r("nv", no_visit=True)] + [_r(f"o{i}", "other") for i in range(6)]
    costs = {"0": Decimal(10), "1": Decimal(12), "2": Decimal(11), "3": Decimal(9), "4": Decimal(100),
             "o0": Decimal(5)}  # в «other» материалы редко — пустые заявки там не сигнал
    got = category_signals(rows, costs)
    assert [s["request_number"] for s in got["no_materials"]] == ["5"]   # «без выезда» не сигнал
    assert [(s["request_number"], s["typical"]) for s in got["above_typical"]] == [("4", "11")]


def test_even_median_and_non_positive_costs():
    rows = [_r(str(i)) for i in range(7)]
    costs = {"0": Decimal(10), "1": Decimal(10), "2": Decimal(20), "3": Decimal(20), "4": Decimal(45),
             "6": Decimal(10), "5": Decimal(-5)}  # −5: сторно в другом периоде — не «материалы есть»
    got = category_signals(rows, costs)
    assert [(s["request_number"], s["typical"]) for s in got["above_typical"]] == [("4", "15")]  # 45 = 3 × 15
    assert [s["request_number"] for s in got["no_materials"]] == ["5"]


def test_small_sample_is_silent():
    rows = [_r(str(i)) for i in range(4)]
    assert category_signals(rows, {"0": Decimal(1), "1": Decimal(1), "2": Decimal(50)}) == {
        "no_materials": [], "above_typical": []}
