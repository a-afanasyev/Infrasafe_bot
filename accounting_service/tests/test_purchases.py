# ruff: noqa: F811 — фикстуры импортированы из test_operations
"""Закупки (3.2): автомат статусов, порог, дефицит, приход по закупке."""
from decimal import Decimal as D

import pytest

from accounting_service.tests.test_operations import (  # noqa: F401 — фикстуры
    EARLY, app, cable, client, code, db, ok,
)


def purchase(client, *lines, supplier_id=None):
    return client.post("/v1/purchases", json={"supplier_id": supplier_id, "lines": list(lines)})


def line(material_id, qty, price=None, source="stock_up", ref=None):
    return {"material_id": material_id, "qty": str(qty), "price": None if price is None else str(price),
            "source_kind": source, "source_ref": ref}


def receipt(client, material_id, qty, purchase_id, amount="100"):
    return client.post("/v1/receipts", json={
        "doc_date": EARLY.isoformat(), "attachment_media_ids": [11], "purchase_id": purchase_id,
        "lines": [{"material_id": material_id, "qty": str(qty), "amount": amount}]})


def act(client, purchase_id, action, **body):
    return client.post(f"/v1/purchases/{purchase_id}/{action}", json=body or None)


def test_validation_and_draft_edit(client, cable):
    assert code(purchase(client, line(cable["id"], 1, source="request"))) == "validation"  # без номера
    assert code(purchase(client, line(cable["id"], "0.0001"))) == "validation"
    assert purchase(client, line(999, 1)).status_code == 404
    draft = ok(purchase(client, line(cable["id"], 2, 1500, "request", "261210-001")))
    assert draft["status"] == "draft" and D(draft["total_amount"]) == D("3000")
    edited = ok(client.put(f"/v1/purchases/{draft['id']}", json={"lines": [line(cable["id"], 3, 1000)]}))
    assert [ln["qty"] for ln in edited["lines"]] == ["3.000"] and D(edited["total_amount"]) == D("3000")


def test_no_threshold_needs_manager_and_return(client, cable, monkeypatch):
    monkeypatch.delenv("ACCOUNTING_PURCHASE_THRESHOLD", raising=False)
    draft = ok(purchase(client, line(cable["id"], 1, 10)))
    assert ok(act(client, draft["id"], "submit"))["status"] == "pending_approval"
    assert code(act(client, draft["id"], "submit")) == "purchase_wrong_status"
    assert act(client, draft["id"], "return").status_code == 422
    assert ok(act(client, draft["id"], "return", reason="дорого"))["status"] == "draft"
    ok(act(client, draft["id"], "submit"))
    approved = ok(act(client, draft["id"], "approve"))
    assert approved["status"] == "approved" and approved["approved_by"] == "7"
    assert code(client.put(f"/v1/purchases/{draft['id']}", json={"lines": [line(cable["id"], 1)]})) \
        == "purchase_wrong_status"


@pytest.mark.parametrize("price,expected", [("500", "approved"), ("501", "pending_approval"),
                                            (None, "pending_approval"), ("0", "pending_approval")])
def test_threshold(client, cable, monkeypatch, price, expected):
    monkeypatch.setenv("ACCOUNTING_PURCHASE_THRESHOLD", "1000")
    draft = ok(purchase(client, line(cable["id"], 2, price)))
    assert ok(act(client, draft["id"], "submit"))["status"] == expected


def test_receipt_by_purchase_closes_and_reversal_reopens(client, cable):
    draft = ok(purchase(client, line(cable["id"], 1, source="request", ref="261210-001"), line(cable["id"], 2)))
    assert code(receipt(client, cable["id"], 1, draft["id"])) == "purchase_wrong_status"  # не утверждена
    ok(act(client, draft["id"], "submit"))
    ok(act(client, draft["id"], "approve"))
    first = ok(receipt(client, cable["id"], 2, draft["id"]))  # 2 бухты = 200 м
    assert first["purchase_id"] == draft["id"]
    state = ok(client.get("/v1/purchases"))[0]
    assert state["status"] == "approved" and [ln["qty_received"] for ln in state["lines"]] == ["1.000", "1.000"]
    last = ok(receipt(client, cable["id"], 1, draft["id"]))
    assert ok(client.get("/v1/purchases", params={"status": "closed"}))[0]["id"] == draft["id"]
    assert code(receipt(client, cable["id"], 1, draft["id"])) == "purchase_wrong_status"
    ok(client.post(f"/v1/receipts/{first['id']}/reverse", json={"reason": "ошибка"}))
    state = ok(client.get("/v1/purchases"))[0]
    assert state["status"] == "approved" and [ln["qty_received"] for ln in state["lines"]] == ["1.000", "0.000"]
    # закрыта вручную с недопоставкой — сторно прихода её не переоткрывает
    ok(act(client, draft["id"], "close"))
    ok(client.post(f"/v1/receipts/{last['id']}/reverse", json={"reason": "ошибка"}))
    assert ok(client.get("/v1/purchases"))[0]["status"] == "closed"


def test_receipt_rejects_material_outside_purchase(client, cable):
    other = ok(client.post("/v1/materials", json={"name": "Хомут", "category_id": cable["category_id"],
                                                 "unit": "шт", "is_integer": True}))
    draft = ok(purchase(client, line(cable["id"], 1)))
    ok(act(client, draft["id"], "submit"))
    ok(act(client, draft["id"], "approve"))
    assert code(receipt(client, other["id"], 1, draft["id"])) == "not_in_purchase"


def test_deficit_counts_stock_and_open_orders(client, cable):
    ok(client.put(f"/v1/materials/{cable['id']}", json={
        "name": cable["name"], "category_id": cable["category_id"], "unit": "м", "purchase_unit": "бухта",
        "purchase_factor": "100", "min_stock": "250"}))
    ok(client.post("/v1/receipts", json={"doc_date": EARLY.isoformat(), "attachment_media_ids": [11],
                                         "lines": [{"material_id": cable["id"], "qty": "1", "amount": "100"}]}))
    row = ok(client.get("/v1/purchases/deficit"))["deficit"][0]
    assert (D(row["stock"]), D(row["deficit"])) == (D(100), D(150))
    draft = ok(purchase(client, line(cable["id"], 1, source="request", ref="261210-005")))
    result = ok(client.get("/v1/purchases/deficit"))
    assert D(result["deficit"][0]["on_order"]) == D(100) and result["ordered_requests"] == ["261210-005"]
    ok(act(client, draft["id"], "close"))
    assert ok(client.get("/v1/purchases/deficit"))["ordered_requests"] == []
