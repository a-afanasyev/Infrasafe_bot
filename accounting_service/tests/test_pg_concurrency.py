"""Гонки проведения на настоящем PostgreSQL под рантайм-ролью (план, PR 2.2).

Гоняется в CI-джобе accounting-migration-drift после `alembic upgrade head`.
Без ACCOUNTING_PG_APP_URL пропускается.
"""
import os
import threading
import uuid
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from accounting_service.app import create_app
from accounting_service.ops.common import today

APP_URL = os.getenv("ACCOUNTING_PG_APP_URL")
OWNER_URL = os.getenv("ACCOUNTING_PG_OWNER_URL")
pytestmark = pytest.mark.skipif(not (APP_URL and OWNER_URL), reason="нужен PostgreSQL CI-джобы")

TOKEN = "pg-token-1234567890123456789012345678"
HEADERS = {"X-Service-Token": TOKEN, "X-Actor-Id": "1", "X-Actor-Name": "ci"}
DAY = today() - timedelta(days=1)


@pytest.fixture(scope="module")
def client():
    with TestClient(create_app(APP_URL, TOKEN), headers=HEADERS) as c:
        yield c
    # Чистка — владельцем: у рантайм-роли нет DELETE на операции (append-only).
    engine = create_engine(OWNER_URL)
    with engine.begin() as db:
        db.execute(text("UPDATE warehouses SET inventory_lock_id = NULL"))
        db.execute(text("TRUNCATE ledger_entries, issue_allocations, issues, issue_postings, batches, "
                        "receipt_docs, inventory_lines, inventories, purchase_lines, purchases, materials, "
                        "material_categories, periods, audit_log CASCADE"))
    engine.dispose()


@pytest.fixture
def material(client):
    category = client.post("/v1/categories", json={"name": f"cat-{uuid.uuid4()}"}).json()
    item = client.post("/v1/materials", json={"name": f"m-{uuid.uuid4()}", "category_id": category["id"],
                                              "unit": "шт", "is_integer": True}).json()
    response = client.post("/v1/receipts", json={"doc_date": DAY.isoformat(), "attachment_media_ids": [1],
                                                 "lines": [{"material_id": item["id"], "qty": "1", "amount": "10"}]})
    assert response.status_code == 200, response.text
    return item["id"]


def body(material_id, posting_id=None):
    return {"posting_id": str(posting_id or uuid.uuid4()), "doc_type": "request", "op_date": DAY.isoformat(),
            "request_number": "261210-900",
            "lines": [{"line_id": str(uuid.uuid4()), "material_id": material_id, "qty": "1"}]}


def race(client, *payloads):
    """Отправить команды одновременно; вернуть ответы в порядке аргументов."""
    barrier = threading.Barrier(len(payloads))
    results = [None] * len(payloads)

    def run(i, payload):
        barrier.wait()
        url, kwargs = payload if isinstance(payload, tuple) else ("/v1/issues/post", {"json": payload})
        results[i] = client.post(url, **kwargs)

    threads = [threading.Thread(target=run, args=(i, p)) for i, p in enumerate(payloads)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return results


def test_parallel_materials_in_one_category_get_distinct_skus(client):
    """Артикул выдаётся под блокировкой строки категории: параллельные создания не делят номер."""
    category = client.post("/v1/categories", json={"name": f"cat-{uuid.uuid4()}", "prefix": "RACE"}).json()
    payloads = [("/v1/materials", {"json": {"name": f"m-{uuid.uuid4()}", "category_id": category["id"], "unit": "шт"}})
                for _ in range(4)]
    responses = race(client, *payloads)
    assert [r.status_code for r in responses] == [200] * 4, [r.text for r in responses]
    assert sorted(r.json()["sku"] for r in responses) == ["RACE-0001", "RACE-0002", "RACE-0003", "RACE-0004"]


def stock_of(client, material_id):
    rows = {row["material_id"]: row for row in client.get("/v1/stock").json()}
    return rows.get(material_id, {"qty": "0"})["qty"]


def test_two_postings_on_one_item_one_wins(client, material):
    first, second = race(client, body(material), body(material))
    assert sorted([first.status_code, second.status_code]) == [200, 409]
    loser = first if first.status_code == 409 else second
    assert loser.json()["detail"]["code"] == "insufficient_stock"
    assert stock_of(client, material) == "0"


def test_same_key_in_parallel_posts_once(client, material):
    payload = body(material)
    first, second = race(client, payload, payload)
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert stock_of(client, material) == "0"


def test_reversal_against_posting(client, material):
    issue_id = client.post("/v1/issues/post", json=body(material)).json()["issues"][0]["issue_id"]
    reversal, post = race(client, (f"/v1/issues/{issue_id}/reverse", {"json": {"reason": "ошибка"}}),
                          body(material))
    assert reversal.status_code == 200
    # Списание прошло, только если сторно успело вернуть штуку раньше.
    assert stock_of(client, material) == ("0" if post.status_code == 200 else "1.000")


def test_parallel_deletes_return_stock_once(client, material):
    """A15-20: два удаления одной выдачи — остаток возвращается один раз."""
    for _ in range(5):
        issue_id = client.post("/v1/issues/post", json=body(material)).json()["issues"][0]["issue_id"]
        call = (f"/v1/issues/{issue_id}/delete", {"json": {"reason": "ошибка ввода"}})
        assert sorted(r.status_code for r in race(client, call, call)) == [200, 404]
        assert stock_of(client, material) == "1.000"


def test_inventory_start_against_posting(client, material):
    """3.3: списание либо успело до блокировки (и ведомость его видит), либо отказано."""
    start, post = race(client, ("/v1/inventories", {"json": {}}), body(material))
    assert start.status_code == 200, start.text
    book = {line["material_id"]: line["qty_book"] for line in start.json()["lines"]}[material]
    if post.status_code == 200:
        assert book == "0.000"
    else:
        assert post.json()["detail"]["code"] == "warehouse_locked" and book == "1.000"
    aborted = client.post(f"/v1/inventories/{start.json()['id']}/abort", json={"reason": "тест гонки"})
    assert aborted.status_code == 200, aborted.text


def test_purchase_draft_edit_replaces_lines(client, material):
    """Рантайм-роль может заменить позиции черновика (DELETE на purchase_lines, accounting_0002)."""
    line = {"material_id": material, "qty": "1", "source_kind": "stock_up"}
    draft = client.post("/v1/purchases", json={"lines": [line]}).json()
    edited = client.put(f"/v1/purchases/{draft['id']}", json={"lines": [{**line, "qty": "2"}]})
    assert edited.status_code == 200, edited.text
    assert [ln["qty"] for ln in edited.json()["lines"]] == ["2.000"]


def test_ledger_rebuild_and_registers_under_runtime_role(client, material):
    """4.1 на PG: пересборка правит проводки рантайм-ролью, регистры считаются тем же SQL."""
    rules = client.get("/v1/posting-rules").json()
    rule = next(r for r in rules if (r["op_type"], r["purpose"]) == ("receipt", "purchase"))
    params = {"date_from": DAY.replace(day=1).isoformat(), "date_to": today().isoformat()}
    try:
        assert client.put(f"/v1/posting-rules/{rule['id']}", json={"debit": "1010", "credit": "6990"}).status_code == 200
        rebuilt = client.post("/v1/ledger/rebuild", json={"month": DAY.isoformat()})
        assert rebuilt.status_code == 200 and rebuilt.json()["changed"] >= 1, rebuilt.text
        journal = client.get("/v1/ledger/journal", params={**params, "account": "6990"}).json()
        assert journal["entries"] and all(e["credit"] == "6990" for e in journal["entries"])
    finally:
        client.put(f"/v1/posting-rules/{rule['id']}", json={"debit": rule["debit"], "credit": rule["credit"]})
        client.post("/v1/ledger/rebuild", json={"month": DAY.isoformat()})
    card = client.get("/v1/ledger/card", params={**params, "account": "1010"}).json()
    balance = client.get("/v1/ledger/balance", params=params).json()
    assert card["closing"] == balance["total"]["closing"] and card["opening"] == "0.00"


def test_close_against_posting_into_that_month(client, material):
    """4.2: закрытие (FOR UPDATE месяца) против проведения (FOR SHARE) — либо проведение успело до
    закрытия, либо получило period_closed; проводки в закрытом месяце после закрытия не появляются."""
    prev = today().replace(day=1) - timedelta(days=1)
    month = prev.replace(day=1).isoformat()
    receipt = client.post("/v1/receipts", json={"doc_date": prev.isoformat(), "attachment_media_ids": [1],
                                                "lines": [{"material_id": material, "qty": "5", "amount": "50"}]})
    assert receipt.status_code == 200, receipt.text
    late = {**body(material), "op_date": prev.isoformat()}
    try:
        closed, posted = race(client, ("/v1/periods/close", {"json": {"month": month}}), late)
        assert closed.status_code == 200, closed.text
        assert posted.status_code == 200 or posted.json()["detail"]["code"] == "period_closed", posted.text
        again = client.post("/v1/issues/post", json={**body(material), "op_date": prev.isoformat()})
        assert again.json()["detail"]["code"] == "period_closed"
    finally:
        client.post("/v1/periods/reopen", json={"month": month, "reason": "чистка теста"})


def test_close_against_rebuild_does_not_deadlock(client, material):
    """Закрытие (месяц FOR UPDATE → чтение правила) против пересборки (правила FOR UPDATE → месяц FOR SHARE)."""
    prev = today().replace(day=1) - timedelta(days=1)
    month = prev.replace(day=1).isoformat()
    client.post("/v1/receipts", json={"doc_date": prev.isoformat(), "attachment_media_ids": [1],
                                      "lines": [{"material_id": material, "qty": "1", "amount": "5"}]})
    try:
        for _ in range(5):
            closed, rebuilt = race(client, ("/v1/periods/close", {"json": {"month": month}}),
                                   ("/v1/ledger/rebuild", {"json": {"month": month}}))
            assert closed.status_code == 200, closed.text
            assert rebuilt.status_code == 200 or rebuilt.json()["detail"]["code"] == "period_closed", rebuilt.text
            client.post("/v1/periods/reopen", json={"month": month, "reason": "повтор гонки"})
    finally:
        client.post("/v1/periods/reopen", json={"month": month, "reason": "чистка теста"})


def test_export_of_closed_month_under_runtime_role(client, material):
    """4.3 на PG: версия выгрузки пишется рантайм-ролью; повтор без переоткрытия — та же версия."""
    prev = today().replace(day=1) - timedelta(days=1)
    month = prev.replace(day=1).isoformat()
    client.post("/v1/receipts", json={"doc_date": prev.isoformat(), "attachment_media_ids": [1],
                                      "lines": [{"material_id": material, "qty": "1", "amount": "5"}]})
    try:
        assert client.post("/v1/periods/close", json={"month": month}).status_code == 200
        first = client.post("/v1/exports", json={"month": month})
        assert first.status_code == 200, first.text
        assert client.post("/v1/exports", json={"month": month}).json()["version"] == first.json()["version"]
    finally:
        client.post("/v1/periods/reopen", json={"month": month, "reason": "чистка теста"})
