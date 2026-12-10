# ruff: noqa: F811 — фикстуры импортированы из test_operations
"""Закрытие и переоткрытие месяца (4.2): K6, условия И13 сервиса, K5, порядок месяцев."""
from datetime import timedelta
from decimal import Decimal as D

from sqlalchemy import select

from accounting_service.models import Batch
from accounting_service.tests.test_operations import (  # noqa: F401 — фикстуры
    TODAY, app, cable, client, code, db, ok, posting, receive,
)

PREV = TODAY.replace(day=1) - timedelta(days=1)  # последний день прошлого месяца
PREV2 = PREV.replace(day=1) - timedelta(days=1)


def close(client, day):
    return client.post("/v1/periods/close", json={"month": day.replace(day=1).isoformat()})


def blocker_codes(response):
    return [b["code"] for b in response.json()["detail"]["blockers"]]


def test_close_freezes_month_and_reopen_needs_reason(client, cable):
    receive(client, cable["id"], 1, 1000, doc_date=PREV)
    assert blocker_codes(close(client, TODAY)) == ["month_not_finished", "previous_period_open"]
    ok(close(client, PREV))
    assert code(close(client, PREV)) == "already_closed"
    assert code(client.post("/v1/issues/post", json=posting(cable["id"], 1, op_date=PREV))) == "period_closed"
    ok(client.post("/v1/issues/post", json=posting(cable["id"], 1, op_date=TODAY)))  # текущий месяц открыт
    month = PREV.replace(day=1).isoformat()
    assert client.post("/v1/periods/reopen", json={"month": month, "reason": ""}).status_code == 422
    reopened = ok(client.post("/v1/periods/reopen", json={"month": month, "reason": "ошибка в накладной"}))
    assert reopened["closed_at"] is None and reopened["reopen_log"][0]["reason"] == "ошибка в накладной"
    ok(client.post("/v1/issues/post", json=posting(cable["id"], 1, op_date=PREV)))
    assert code(client.post("/v1/periods/reopen", json={"month": month, "reason": "ещё раз"})) == "period_open"


def test_inventory_and_k5_block_closing(client, cable, db):
    receive(client, cable["id"], 1, 1000, doc_date=PREV)
    sheet = ok(client.post("/v1/inventories", json={}))
    assert blocker_codes(close(client, PREV)) == ["inventory_in_progress"]
    ok(client.post(f"/v1/inventories/{sheet['id']}/abort", json={"reason": "отмена"}))
    db.scalars(select(Batch)).one().amount_remaining = D("999.00")  # склад разошёлся с проводками
    db.commit()
    response = close(client, PREV)
    assert blocker_codes(response) == ["k5_mismatch"]
    assert response.json()["detail"]["blockers"][0] | {} == {"code": "k5_mismatch", "ledger": "1000.00", "stock": "999.00"}
    assert ok(client.get("/v1/periods/blockers", params={"month": PREV.isoformat()}))["blockers"][0]["code"] == "k5_mismatch"


def test_months_close_and_reopen_in_order(client, cable):
    receive(client, cable["id"], 1, 1000, doc_date=PREV2)
    receive(client, cable["id"], 1, 1000, doc_date=PREV)
    assert blocker_codes(close(client, PREV)) == ["previous_period_open"]
    ok(close(client, PREV2))
    ok(close(client, PREV))
    assert code(client.post("/v1/periods/reopen", json={"month": PREV2.replace(day=1).isoformat(),
                                                        "reason": "правка"})) == "later_period_closed"
    # месяц без операций перед закрытыми — тоже закрыт: задним числом туда не провести
    gap = PREV2.replace(day=1) - timedelta(days=1)
    assert code(client.post("/v1/receipts", json={"doc_date": gap.isoformat(), "attachment_media_ids": [1],
                                                  "lines": [{"material_id": cable["id"], "qty": "1",
                                                             "amount": "1"}]})) == "period_closed"
    assert [p["month"] for p in ok(client.get("/v1/periods"))][:2] == [
        PREV.replace(day=1).isoformat(), PREV2.replace(day=1).isoformat()]
