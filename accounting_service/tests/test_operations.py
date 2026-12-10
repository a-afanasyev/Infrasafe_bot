"""Операции склада через HTTP (sqlite): справочники, приход, проведение, сторно.

Гонки и блокировки PostgreSQL — в test_pg_concurrency.py (CI-джоба дрейфа).
"""
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from accounting_service.app import create_app
from accounting_service.models import MONEY, Batch, LedgerEntry, Period, PostingRule, Warehouse
from accounting_service.ops.common import today

TOKEN = "test-token-123456789012345678901234"
HEADERS = {"X-Service-Token": TOKEN, "X-Actor-Id": "7", "X-Actor-Name": "%D0%98%D0%B2%D0%B0%D0%BD"}
TODAY = today()
EARLY, LATE = TODAY - timedelta(days=3), TODAY - timedelta(days=1)


@pytest.fixture
def app(tmp_path):
    application = create_app(f"sqlite:///{tmp_path / 'accounting.db'}", TOKEN, initialize=True)
    with TestClient(application):
        yield application


@pytest.fixture
def client(app):
    with TestClient(app, headers=HEADERS) as c:
        yield c


@pytest.fixture
def db(app):
    with Session(app.state.engine) as session:
        yield session


def ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


def code(response):
    return response.json()["detail"]["code"]


@pytest.fixture
def cable(client):
    """Кабель: учётная единица — метр, закупка бухтами по 100 м."""
    category = ok(client.post("/v1/categories", json={"name": "Электрика"}))
    return ok(client.post("/v1/materials", json={
        "name": "Кабель ВВГ 3×2.5", "category_id": category["id"], "unit": "м",
        "purchase_unit": "бухта", "purchase_factor": "100"}))


def receive(client, material_id, qty, amount, doc_date=EARLY):
    return ok(client.post("/v1/receipts", json={
        "doc_date": doc_date.isoformat(), "attachment_media_ids": [11],
        "lines": [{"material_id": material_id, "qty": str(qty), "amount": str(amount)}]}))


def posting(material_id, qty, *, op_date=LATE, posting_id=None, doc_type="request", **extra):
    body = {"posting_id": str(posting_id or uuid.uuid4()), "doc_type": doc_type, "op_date": op_date.isoformat(),
            "request_number": "261210-001", "lines": [
                {"line_id": str(uuid.uuid4()), "material_id": material_id, "qty": str(qty)}]}
    return {**body, **extra}


def k5(db) -> tuple[D, D]:
    """Сальдо 1010 по проводкам и сумма остатков партий — обязаны совпасть."""
    def total(column, *where):
        return D(db.scalar(select(func.coalesce(func.sum(column, type_=MONEY), 0)).where(*where)) or 0)
    debit = total(LedgerEntry.amount, LedgerEntry.debit == "1010")
    credit = total(LedgerEntry.amount, LedgerEntry.credit == "1010")
    return debit - credit, total(Batch.amount_remaining)


def test_defaults_seeded_once(client, db):
    assert [w.name for w in db.scalars(select(Warehouse))] == ["Основной склад"]


def test_catalog_duplicate_and_frozen_unit(client, cable):
    assert code(client.post("/v1/materials", json={**cable, "id": None})) == "duplicate_name"
    receive(client, cable["id"], 1, "100.00")
    changed = client.put(f"/v1/materials/{cable['id']}", json={**cable, "purchase_factor": "50"})
    assert code(changed) == "material_has_movements"
    renamed = ok(client.put(f"/v1/materials/{cable['id']}", json={**cable, "name": "Кабель ВВГнг 3×2.5"}))
    assert renamed["name"] == "Кабель ВВГнг 3×2.5"


def test_receipt_needs_attachment_and_converts_units(client, cable, db):
    no_file = client.post("/v1/receipts", json={"doc_date": EARLY.isoformat(), "lines": [
        {"material_id": cable["id"], "qty": "2", "amount": "1000.00"}]})
    assert code(no_file) == "attachment_required"
    receive(client, cable["id"], 2, "1000.00")
    assert ok(client.get("/v1/stock")) == [{"material_id": cable["id"], "qty": "200.000", "amount": "1000.00"}]
    entry = db.scalar(select(LedgerEntry))
    assert (entry.debit, entry.credit, entry.amount) == ("1010", "6010", D("1000.00"))


def test_receipt_date_rules(client, cable):
    future = client.post("/v1/receipts", json={"doc_date": (TODAY + timedelta(days=1)).isoformat(),
                                               "attachment_media_ids": [1], "lines": [
        {"material_id": cable["id"], "qty": "1", "amount": "1"}]})
    assert code(future) == "op_date_in_future"


def test_fifo_kopecks_and_k5(client, cable, db):
    receive(client, cable["id"], "0.03", "10.00")         # 3 м за 10.00: 3.333… за метр
    receive(client, cable["id"], 1, "100.00", LATE)      # 100 м за 100.00
    first = ok(client.post("/v1/issues/post", json=posting(cable["id"], 1)))
    second = ok(client.post("/v1/issues/post", json=posting(cable["id"], 2)))
    assert first["issues"][0]["total_cost"] == "3.33"
    assert second["issues"][0]["total_cost"] == "6.67"   # последний расход партии забрал копейку
    third = ok(client.post("/v1/issues/post", json=posting(cable["id"], 10)))
    assert third["issues"][0]["total_cost"] == "10.00"
    balance, remaining = k5(db)
    assert balance == remaining == D("90.00")


def test_posting_is_idempotent_by_key(client, cable):
    receive(client, cable["id"], 1, "100.00")
    body = posting(cable["id"], 5)
    first = ok(client.post("/v1/issues/post", json=body))
    assert ok(client.post("/v1/issues/post", json=body)) == first
    assert ok(client.get("/v1/stock"))[0]["qty"] == "95.000"
    changed = {**body, "lines": [{**body["lines"][0], "qty": "6"}]}
    assert code(client.post("/v1/issues/post", json=changed)) == "posting_conflict"
    stored = {k: v for k, v in first.items() if k != "low_stock"}  # «ниже минимума» — только в ответе (5.1)
    assert ok(client.get(f"/v1/issues/postings/{body['posting_id']}")) == stored
    assert code(client.get(f"/v1/issues/postings/{uuid.uuid4()}")) == "posting_not_found"


def test_posting_is_all_or_nothing(client, cable):
    receive(client, cable["id"], 1, "100.00")
    category = ok(client.get("/v1/categories"))[0]
    glue = ok(client.post("/v1/materials", json={"name": "Клей", "category_id": category["id"], "unit": "шт",
                                                  "is_integer": True}))
    body = posting(cable["id"], 5)
    body["lines"].append({"line_id": str(uuid.uuid4()), "material_id": glue["id"], "qty": "1"})
    refused = client.post("/v1/issues/post", json=body)
    assert refused.status_code == 409 and refused.json()["detail"]["available"] == "0"
    assert ok(client.get("/v1/stock"))[0]["qty"] == "100.000"
    assert code(client.get(f"/v1/issues/postings/{body['posting_id']}")) == "posting_not_found"


def test_backdated_issue_cannot_take_a_later_batch(client, cable):
    receive(client, cable["id"], 1, "100.00", LATE)
    refused = client.post("/v1/issues/post", json=posting(cable["id"], 1, op_date=EARLY))
    assert code(refused) == "insufficient_stock"


def test_integer_material_and_object_issue_rules(client, cable):
    category = ok(client.get("/v1/categories"))[0]
    lamp = ok(client.post("/v1/materials", json={"name": "Лампа", "category_id": category["id"], "unit": "шт",
                                                  "is_integer": True}))
    receive(client, lamp["id"], 10, "500.00")
    assert code(client.post("/v1/issues/post", json=posting(lamp["id"], "1.5"))) == "validation"
    no_reason = posting(lamp["id"], 1, doc_type="object", object_kind="general", photo_media_ids=[5])
    assert code(client.post("/v1/issues/post", json=no_reason)) == "reason_required"
    no_photo = posting(lamp["id"], 1, doc_type="object", object_kind="yard", reason="замена во дворе")
    assert code(client.post("/v1/issues/post", json=no_photo)) == "photos_required"
    general = posting(lamp["id"], 1, doc_type="object", object_kind="general", reason="офис",
                      no_photo_reason="ввод задним числом")
    ok(client.post("/v1/issues/post", json=general))


def test_reversal_restores_batch_and_ledger(client, cable, db):
    receive(client, cable["id"], 1, "100.00")
    issue_id = ok(client.post("/v1/issues/post", json=posting(cable["id"], 30)))["issues"][0]["issue_id"]
    assert ok(client.get("/v1/issues", params={"request_number": "261210-001"}))[0]["total_cost"] == "30.00"
    reversal = ok(client.post(f"/v1/issues/{issue_id}/reverse", json={"reason": "внесено по ошибке"}))
    assert reversal["reversal_of_issue_id"] == issue_id
    assert ok(client.get("/v1/stock"))[0] == {"material_id": cable["id"], "qty": "100.000", "amount": "100.00"}
    again = client.post(f"/v1/issues/{issue_id}/reverse", json={"reason": "ещё раз"})
    assert code(again) == "already_reversed"
    balance, remaining = k5(db)
    assert balance == remaining == D("100.00")


def test_receipt_reversal_only_when_untouched(client, cable, db):
    doc = receive(client, cable["id"], 1, "100.00")
    issue_id = ok(client.post("/v1/issues/post", json=posting(cable["id"], 1)))["issues"][0]["issue_id"]
    assert code(client.post(f"/v1/receipts/{doc['id']}/reverse", json={"reason": "ошибка"})) == "receipt_consumed"
    ok(client.post(f"/v1/issues/{issue_id}/reverse", json={"reason": "ошибка"}))
    ok(client.post(f"/v1/receipts/{doc['id']}/reverse", json={"reason": "ошибка"}))
    assert ok(client.get("/v1/stock")) == []
    assert k5(db) == (D("0"), D("0"))


def test_closed_period_and_locked_warehouse(client, cable, db):
    receive(client, cable["id"], 1, "100.00", LATE)  # приход заводит строку месяца LATE
    db.execute(Period.__table__.update().values(closed_at=datetime.now(timezone.utc)))
    db.commit()
    assert code(client.post("/v1/issues/post", json=posting(cable["id"], 1))) == "period_closed"
    db.execute(Period.__table__.update().values(closed_at=None))
    db.execute(Warehouse.__table__.update().values(inventory_lock_id=1))
    db.commit()
    assert code(client.post("/v1/issues/post", json=posting(cable["id"], 1))) == "warehouse_locked"


def test_missing_posting_rule_refuses(client, cable, db):
    receive(client, cable["id"], 1, "100.00")
    db.execute(PostingRule.__table__.delete().where(PostingRule.purpose == "request"))
    db.commit()
    assert code(client.post("/v1/issues/post", json=posting(cable["id"], 1))) == "posting_rule_missing"


def test_put_is_partial_and_keeps_deactivation(client, cable):
    ok(client.put(f"/v1/materials/{cable['id']}", json={**cable, "is_active": False}))
    renamed = ok(client.put(f"/v1/materials/{cable['id']}", json={
        "name": "Кабель ВВГ 3×1.5", "category_id": cable["category_id"], "unit": "м"}))
    assert renamed["is_active"] is False and renamed["purchase_factor"] == "100.000"


def test_line_cannot_be_posted_twice_and_qty_spelling_is_one_content(client, cable):
    receive(client, cable["id"], 1, "100.00")
    body = posting(cable["id"], "5")
    first = ok(client.post("/v1/issues/post", json=body))
    same = {**body, "lines": [{**body["lines"][0], "qty": "5.000"}]}
    assert ok(client.post("/v1/issues/post", json=same)) == first
    reused = {**body, "posting_id": str(uuid.uuid4())}
    assert code(client.post("/v1/issues/post", json=reused)) == "line_already_posted"


def test_huge_ids_are_validation_errors(client):
    huge = client.put(f"/v1/materials/{10**30}", json={"name": "x", "category_id": 1, "unit": "м"})
    assert huge.status_code == 422
