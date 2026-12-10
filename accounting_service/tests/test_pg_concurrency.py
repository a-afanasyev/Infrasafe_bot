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
