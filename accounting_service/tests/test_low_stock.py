# ruff: noqa: F811 — фикстуры импортированы из test_operations
"""5.1 (Р34): «ниже минимума» — только в момент пересечения порога, не на каждом расходе и не на повторе."""
from accounting_service.tests.test_operations import (  # noqa: F401 — фикстуры
    app, cable, client, db, ok, posting, receive,
)


def _min_stock(client, material, value):
    fields = ("name", "category_id", "unit", "purchase_unit", "purchase_factor", "is_integer")
    ok(client.put(f"/v1/materials/{material['id']}", json={**{k: material[k] for k in fields}, "min_stock": value}))


def test_low_stock_only_when_crossing_the_minimum(client, cable):
    _min_stock(client, cable, "50")
    receive(client, cable["id"], 1, "100.00")                         # 100 м
    assert ok(client.post("/v1/issues/post", json=posting(cable["id"], 40)))["low_stock"] == []   # 60 ≥ 50
    body = posting(cable["id"], 20)
    crossed = ok(client.post("/v1/issues/post", json=body))["low_stock"]                           # 40 < 50
    assert [(m["material_id"], m["qty"], m["min_stock"]) for m in crossed] == [(cable["id"], "40.000", "50.000")]
    assert ok(client.post("/v1/issues/post", json=body))["low_stock"] == []                       # повтор
    assert ok(client.post("/v1/issues/post", json=posting(cable["id"], 5)))["low_stock"] == []    # уже ниже


def test_inventory_shortage_below_minimum(client, cable):
    _min_stock(client, cable, "50")
    receive(client, cable["id"], 1, "100.00")
    inv = ok(client.post("/v1/inventories", json={}))
    ok(client.put(f"/v1/inventories/{inv['id']}/facts", json={"facts": [{"material_id": cable["id"], "qty_fact": "30"}]}))
    posted = ok(client.post(f"/v1/inventories/{inv['id']}/post", json={"in_requests": [], "decisions": []}))
    assert [m["material_id"] for m in posted["low_stock"]] == [cable["id"]]


def test_receipt_reversal_below_minimum(client, cable):
    _min_stock(client, cable, "50")
    receive(client, cable["id"], 1, "100.00")
    doc = receive(client, cable["id"], 40, "400.00")          # 140 м
    ok(client.post("/v1/issues/post", json=posting(cable["id"], 80)))   # 60 ≥ 50
    reversed_ = ok(client.post(f"/v1/receipts/{doc['id']}/reverse", json={"reason": "ошибка ввода"}))
    assert [m["material_id"] for m in reversed_["low_stock"]] == [cable["id"]]   # 60 − 40 = 20 < 50
