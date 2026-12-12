# ruff: noqa: F811 — фикстуры импортированы из test_operations
"""Удаление записей суперадмином (решение владельца 2026-12-12).

Документы удаляются только в открытом месяце и только «нетронутыми»: приход —
пока из его партий ничего не выдавалось, выдача — пока её не сторнировали.
Удаление — обратное проведению: остатки партий, проводки и закупка возвращаются.
Справочник с движениями не удаляется, а скрывается (история не рвётся).
"""
from datetime import datetime, timezone
from decimal import Decimal as D

from sqlalchemy import select

from accounting_service.models import AuditLog, Batch, Issue, IssueAllocation, LedgerEntry, Period, ReceiptDoc
from accounting_service.tests.test_operations import (  # noqa: F401 — фикстуры
    EARLY, app, cable, client, code, db, k5, ok, posting, receive,
)

REASON = {"reason": "ошибка ввода"}


def _issue(client, material_id, qty):
    line = ok(client.post("/v1/issues/post", json=posting(material_id, qty)))["issues"][0]
    return {"id": line["issue_id"]}


def test_delete_issue_returns_stock_and_drops_ledger(client, cable, db):
    receive(client, cable["id"], 1, "100.00")
    issue = _issue(client, cable["id"], 5)
    assert ok(client.get("/v1/stock"))[0]["qty"] == "95.000"

    assert ok(client.post(f"/v1/issues/{issue['id']}/delete", json=REASON)) == {"deleted": True}
    assert ok(client.get("/v1/stock"))[0] == {"material_id": cable["id"], "qty": "100.000", "amount": "100.00"}
    db.expire_all()
    assert db.get(Issue, issue["id"]) is None
    assert db.scalars(select(IssueAllocation)).all() == []
    assert db.scalars(select(LedgerEntry).where(LedgerEntry.source_type == "issue")).all() == []
    balance, remaining = k5(db)
    assert balance == remaining == D("100.00")
    assert db.scalar(select(AuditLog.action).order_by(AuditLog.id.desc())) == "issue.deleted"


def test_reversed_issue_and_its_reversal_are_not_deleted(client, cable):
    receive(client, cable["id"], 1, "100.00")
    issue = _issue(client, cable["id"], 5)
    reversal = ok(client.post(f"/v1/issues/{issue['id']}/reverse", json={"reason": "ошибка"}))
    assert code(client.post(f"/v1/issues/{issue['id']}/delete", json=REASON)) == "issue_reversed"
    assert code(client.post(f"/v1/issues/{reversal['id']}/delete", json=REASON)) == "issue_reversed"


def test_delete_in_closed_month_is_refused(client, cable, db):
    receive(client, cable["id"], 1, "100.00")
    issue = _issue(client, cable["id"], 5)
    month = db.get(Issue, issue["id"]).op_date.replace(day=1)
    db.query(Period).filter(Period.month == month).update({"closed_at": datetime.now(timezone.utc)})
    db.commit()
    assert code(client.post(f"/v1/issues/{issue['id']}/delete", json=REASON)) == "period_closed"


def test_delete_untouched_receipt(client, cable, db):
    doc = receive(client, cable["id"], 2, "1000.00")
    assert ok(client.post(f"/v1/receipts/{doc['id']}/delete", json=REASON)) == {"deleted": True}
    assert ok(client.get("/v1/stock")) == []
    db.expire_all()
    assert db.get(ReceiptDoc, doc["id"]) is None
    assert db.scalars(select(Batch)).all() == []
    assert db.scalars(select(LedgerEntry)).all() == []


def test_receipt_with_issues_is_not_deleted(client, cable):
    doc = receive(client, cable["id"], 1, "100.00")
    issue = _issue(client, cable["id"], 5)
    assert code(client.post(f"/v1/receipts/{doc['id']}/delete", json=REASON)) == "receipt_consumed"
    # и после сторно выдачи партия «помнит» распределение — сначала удаляют выдачу
    ok(client.post(f"/v1/issues/{issue['id']}/reverse", json={"reason": "ошибка"}))
    assert code(client.post(f"/v1/receipts/{doc['id']}/delete", json=REASON)) == "receipt_consumed"


def test_inventory_documents_are_not_deleted(client, cable, db):
    """Излишек (приход surplus) и недостача (выдача shortage) — последствия проведённой
    инвентаризации: их правят инвентаризацией, удаление рассогласовало бы ведомость."""
    receive(client, cable["id"], 1, "100.00")
    issue = _issue(client, cable["id"], 5)
    doc_id = db.scalar(select(ReceiptDoc.id))
    db.query(Issue).filter(Issue.id == issue["id"]).update({"doc_type": "shortage"})
    db.query(ReceiptDoc).filter(ReceiptDoc.id == doc_id).update({"doc_type": "surplus"})
    db.commit()
    assert code(client.post(f"/v1/issues/{issue['id']}/delete", json=REASON)) == "inventory_document"
    assert code(client.post(f"/v1/receipts/{doc_id}/delete", json=REASON)) == "inventory_document"


def test_reason_is_required(client, cable):
    doc = receive(client, cable["id"], 1, "100.00")
    assert client.post(f"/v1/receipts/{doc['id']}/delete", json={"reason": ""}).status_code == 422


def test_material_without_movements_is_deleted_with_movements_hidden(client, cable):
    category_id = cable["category_id"]
    spare = ok(client.post("/v1/materials", json={"name": "Изолента", "category_id": category_id, "unit": "шт",
                                                  "purchase_unit": "шт"}))
    assert ok(client.delete(f"/v1/materials/{spare['id']}")) == {"result": "deleted"}
    receive(client, cable["id"], 1, "100.00")
    assert ok(client.delete(f"/v1/materials/{cable['id']}")) == {"result": "hidden"}
    rows = {m["id"]: m for m in ok(client.get("/v1/materials"))}
    assert spare["id"] not in rows and rows[cable["id"]]["is_active"] is False


def test_category_with_materials_is_not_deleted(client, cable):
    assert code(client.delete(f"/v1/categories/{cable['category_id']}")) == "category_in_use"
    empty = ok(client.post("/v1/categories", json={"name": "Пустая"}))
    assert ok(client.delete(f"/v1/categories/{empty['id']}")) == {"result": "deleted"}


def test_supplier_with_receipts_is_hidden(client, cable):
    used = ok(client.post("/v1/suppliers", json={"name": "ООО Свет"}))
    unused = ok(client.post("/v1/suppliers", json={"name": "ИП Пусто"}))
    ok(client.post("/v1/receipts", json={
        "doc_date": EARLY.isoformat(), "attachment_media_ids": [1], "supplier_id": used["id"],
        "lines": [{"material_id": cable["id"], "qty": "1", "amount": "10.00"}]}))
    assert ok(client.delete(f"/v1/suppliers/{unused['id']}")) == {"result": "deleted"}
    assert ok(client.delete(f"/v1/suppliers/{used['id']}")) == {"result": "hidden"}
