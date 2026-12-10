# ruff: noqa: F811 — фикстуры импортированы из test_operations
"""Инвентаризация (3.3, design 4.1): блокировка, сличение с заявками, недостача, излишек по решению."""
from decimal import Decimal as D

from sqlalchemy import select

from accounting_service.models import Batch, Issue, LedgerEntry
from accounting_service.tests.test_operations import (  # noqa: F401 — фикстуры
    LATE, app, cable, client, code, db, ok, posting, receive,
)


def facts(client, inventory_id, **by_material):
    return client.put(f"/v1/inventories/{inventory_id}/facts", json={"facts": [
        {"material_id": int(mid[1:]), "qty_fact": qty} for mid, qty in by_material.items()]})


def test_lock_blocks_operations_and_abort_unlocks(client, cable):
    receive(client, cable["id"], 1, 1000)  # 100 м
    sheet = ok(client.post("/v1/inventories", json={}))
    assert [(ln["material_id"], ln["qty_book"]) for ln in sheet["lines"]] == [(cable["id"], "100.000")]
    assert code(client.post("/v1/inventories", json={})) == "inventory_in_progress"
    assert code(client.post("/v1/issues/post", json=posting(cable["id"], 1))) == "warehouse_locked"
    assert client.post(f"/v1/inventories/{sheet['id']}/abort", json={"reason": "зависла"}).json()["status"] == "aborted"
    assert code(facts(client, sheet["id"], m1="1")) == "inventory_closed"
    ok(client.post("/v1/issues/post", json=posting(cable["id"], 1)))


def test_post_requires_facts_and_surplus_decision(client, cable, db):
    receive(client, cable["id"], 1, 1000)  # 100 м по 10
    sheet = ok(client.post("/v1/inventories", json={}))
    url = f"/v1/inventories/{sheet['id']}/post"
    assert code(client.post(url, json={})) == "facts_missing"
    assert code(facts(client, sheet["id"], **{f"m{cable['id']}": "-1"})) == "validation"
    ok(facts(client, sheet["id"], **{f"m{cable['id']}": "95"}))
    # в заявках 10 м: ожидается 90, на полке 95 → излишек 5 без решения не проводится
    body = {"in_requests": [{"material_id": cable["id"], "qty": "10"}]}
    assert code(client.post(url, json=body)) == "surplus_decision_required"
    done = ok(client.post(url, json={**body, "decisions": [
        {"material_id": cable["id"], "decision": "post", "price": "12"}]}))
    assert done["status"] == "posted" and done["lines"][0]["qty_in_requests"] == "10.000"
    surplus = db.scalars(select(Batch).where(Batch.qty == D(5))).one()
    assert surplus.total_amount == D("60.00")
    assert db.scalars(select(LedgerEntry).where(LedgerEntry.source_id == surplus.id,
                                                LedgerEntry.source_type == "receipt")).one().credit == "9390"
    ok(client.post("/v1/issues/post", json=posting(cable["id"], 1, op_date=LATE)))  # склад открыт


def test_shortage_is_written_off_fifo_and_old_stock_ignored(client, cable, db):
    receive(client, cable["id"], 1, 1000)
    other = ok(client.post("/v1/materials", json={"name": "Хомут", "category_id": cable["category_id"],
                                                 "unit": "шт", "is_integer": True}))
    sheet = ok(client.post("/v1/inventories", json={}))
    assert code(facts(client, sheet["id"], **{f"m{other['id']}": "1.5"})) == "validation"  # штучный
    ok(facts(client, sheet["id"], **{f"m{cable['id']}": "70", f"m{other['id']}": "3"}))
    ok(client.post(f"/v1/inventories/{sheet['id']}/post", json={"decisions": [
        {"material_id": other["id"], "decision": "ignore"}]}))
    shortage = db.scalars(select(Issue).where(Issue.doc_type == "shortage")).one()
    assert (shortage.qty, shortage.total_cost) == (D(30), D("300.00"))
    assert db.scalars(select(LedgerEntry).where(LedgerEntry.source_type == "issue",
                                                LedgerEntry.source_id == shortage.id)).one().debit == "5910"
    assert not db.scalars(select(Batch).where(Batch.material_id == other["id"])).all()


def test_more_in_requests_than_book_is_not_a_surplus(client, cable, db):
    """Код-ревью 3.3: в заявках 120 при учёте 100, на полке 0 — ожидается 0, не −20 (ложный излишек)."""
    receive(client, cable["id"], 1, 1000)
    sheet = ok(client.post("/v1/inventories", json={}))
    ok(facts(client, sheet["id"], **{f"m{cable['id']}": "0"}))
    done = ok(client.post(f"/v1/inventories/{sheet['id']}/post",
                          json={"in_requests": [{"material_id": cable["id"], "qty": "120"}]}))
    assert done["status"] == "posted"
    assert not db.scalars(select(Issue).where(Issue.doc_type == "shortage")).all()
    assert db.scalars(select(Batch)).one().qty_remaining == D(100)  # учёт не тронут — спишут заявки
    assert [row["lines"] for row in client.get("/v1/inventories").json()] == [[]]  # список без строк
