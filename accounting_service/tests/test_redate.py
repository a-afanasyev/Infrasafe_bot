"""Перенос даты прихода (решение владельца 2026-12-12): документ, партии и проводки — одной датой."""
# ruff: noqa: F811 — фикстуры импортируются из test_operations
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from accounting_service.models import AuditLog, Batch, LedgerEntry, Period, ReceiptDoc
from accounting_service.tests.test_operations import (  # noqa: F401 — фикстуры
    EARLY, LATE, TODAY, app, cable, client, code, db, k5, ok, posting, receive,
)


def redate(client, doc_id, day, reason="дата накладной"):
    return client.post(f"/v1/receipts/{doc_id}/redate", json={"doc_date": day.isoformat(), "reason": reason})


def _dates(db, doc_id):
    db.expire_all()
    batch_ids = list(db.scalars(select(Batch.id).where(Batch.receipt_doc_id == doc_id)))
    return (db.get(ReceiptDoc, doc_id).doc_date,
            {b.op_date for b in db.scalars(select(Batch).where(Batch.receipt_doc_id == doc_id))},
            {e.op_date for e in db.scalars(select(LedgerEntry).where(
                LedgerEntry.source_type == "receipt", LedgerEntry.source_id.in_(batch_ids)))})


def test_untouched_receipt_moves_with_batches_and_ledger(client, cable, db):
    doc = receive(client, cable["id"], 1, "100.00")
    target = EARLY - timedelta(days=2)
    assert ok(redate(client, doc["id"], target)) == {"doc_id": doc["id"], "doc_date": target.isoformat()}
    assert _dates(db, doc["id"]) == (target, {target}, {target})
    entry = db.scalars(select(AuditLog).where(AuditLog.action == "receipt.redated")).one()
    assert entry.payload["from"] == EARLY.isoformat() and entry.payload["to"] == target.isoformat()
    balance, stock = k5(db)
    assert balance == stock


def test_used_receipt_moves_only_up_to_first_issue(client, cable, db):
    doc = receive(client, cable["id"], 1, "100.00")              # EARLY
    ok(client.post("/v1/issues/post", json=posting(cable["id"], 5)))  # выдача LATE
    refused = redate(client, doc["id"], TODAY)
    assert code(refused) == "receipt_used_earlier"
    assert refused.json()["detail"]["first_issue"] == LATE.isoformat()
    ok(redate(client, doc["id"], LATE))                           # ровно на дату выдачи — можно
    assert _dates(db, doc["id"])[0] == LATE
    ok(redate(client, doc["id"], EARLY - timedelta(days=1)))      # раньше — всегда можно
    assert _dates(db, doc["id"])[0] == EARLY - timedelta(days=1)


def test_redate_rules(client, cable, db):
    doc = receive(client, cable["id"], 1, "100.00")
    assert code(redate(client, doc["id"], TODAY + timedelta(days=1))) == "op_date_in_future"
    assert redate(client, doc["id"], EARLY, reason="").status_code == 422
    assert ok(redate(client, doc["id"], EARLY))["doc_date"] == EARLY.isoformat()  # та же дата — ничего не меняется
    assert not db.scalars(select(AuditLog).where(AuditLog.action == "receipt.redated")).first()
    ok(client.post(f"/v1/receipts/{doc['id']}/reverse", json={"reason": "ошибка"}))
    assert code(redate(client, doc["id"], LATE)) == "receipt_reversed"
    assert code(redate(client, 999999, LATE)) == "not_found"


def test_closed_month_is_refused_both_ways(client, cable, db):
    doc = receive(client, cable["id"], 1, "100.00")
    month = EARLY.replace(day=1)
    db.query(Period).filter(Period.month == month).update({"closed_at": datetime.now(timezone.utc)})
    db.commit()
    assert code(redate(client, doc["id"], EARLY - timedelta(days=1))) == "period_closed"
    assert _dates(db, doc["id"])[0] == EARLY
