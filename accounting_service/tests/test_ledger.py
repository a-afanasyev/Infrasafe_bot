# ruff: noqa: F811 — фикстуры импортированы из test_operations
"""Бухгалтерия (4.1): правила проводок, пересборка открытого месяца, регистры."""
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from accounting_service.models import LedgerEntry, Period
from accounting_service.tests.test_operations import (  # noqa: F401 — фикстуры
    EARLY, LATE, TODAY, app, cable, client, code, db, ok, posting, receive,
)

RANGE = {"date_from": min(EARLY, LATE).replace(day=1).isoformat(), "date_to": TODAY.isoformat()}


def _rule(client, op_type, purpose):
    return next(r for r in ok(client.get("/v1/posting-rules")) if (r["op_type"], r["purpose"]) == (op_type, purpose))


def _accounts(db):
    return [(e.source_type, e.debit, e.credit, e.reversal_of is not None)
            for e in db.scalars(select(LedgerEntry).order_by(LedgerEntry.id))]


def test_rule_change_and_rebuild_is_deterministic_with_reversal(client, cable, db):
    receive(client, cable["id"], 1, 1000)
    issue_id = ok(client.post("/v1/issues/post", json=posting(cable["id"], 10)))["issues"][0]["issue_id"]
    ok(client.post(f"/v1/issues/{issue_id}/reverse", json={"reason": "внесено по ошибке"}))
    rule = _rule(client, "issue", "request")
    assert code(client.put(f"/v1/posting-rules/{rule['id']}", json={"debit": "1010", "credit": "1010"})) == "validation"
    ok(client.put(f"/v1/posting-rules/{rule['id']}", json={"debit": "2310", "credit": "1010"}))
    month = min(EARLY, LATE).replace(day=1).isoformat()
    assert code(client.post("/v1/ledger/rebuild", json={"month": "2999-01-01"})) == "validation"
    changed = ok(client.post("/v1/ledger/rebuild", json={"month": month}))["changed"]
    assert changed == 2  # проводка списания и её сторно (даже в следующем месяце)
    db.expire_all()
    assert _accounts(db) == [("receipt", "1010", "6010", False), ("issue", "2310", "1010", False),
                             ("issue_reversal", "1010", "2310", True)]
    assert ok(client.post("/v1/ledger/rebuild", json={"month": month}))["changed"] == 0


def test_closed_month_is_not_rebuilt(client, cable, db):
    receive(client, cable["id"], 1, 1000)
    month = EARLY.replace(day=1)
    db.scalars(select(Period).where(Period.month == month)).one().closed_at = datetime.now(timezone.utc)
    db.commit()
    assert code(client.post("/v1/ledger/rebuild", json={"month": month.isoformat()})) == "period_closed"
    earlier = (month - timedelta(days=1)).replace(day=1)  # без операций, перед закрытым — тоже закрыт
    assert code(client.post("/v1/ledger/rebuild", json={"month": earlier.isoformat()})) == "period_closed"


def test_registers_card_and_balance_agree(client, cable, db):
    receive(client, cable["id"], 1, 1000)  # 100 м по 10
    ok(client.post("/v1/issues/post", json=posting(cable["id"], 30)))
    journal = ok(client.get("/v1/ledger/journal", params={**RANGE, "account": "1010"}))
    assert [(e["debit"], e["credit"], e["amount"]) for e in journal["entries"]] == [
        ("1010", "6010", "1000.00"), ("2010", "1010", "300.00")]
    assert journal["entries"][0]["material_name"] == cable["name"] and not journal["has_more"]
    card = ok(client.get("/v1/ledger/card", params={**RANGE, "account": "1010"}))
    assert (card["opening"], card["debit"], card["credit"], card["closing"]) == ("0.00", "1000.00", "300.00", "700.00")
    balance = ok(client.get("/v1/ledger/balance", params=RANGE))
    assert [(r["material_id"], r["closing"]) for r in balance["rows"]] == [(cable["id"], "700.00")]
    assert balance["total"]["closing"] == card["closing"]
    later = ok(client.get("/v1/ledger/card", params={"account": "1010", "date_from": TODAY.isoformat(),
                                                     "date_to": TODAY.isoformat()}))
    assert (later["opening"], later["closing"], later["entries"]) == ("700.00", "700.00", [])
    assert code(client.get("/v1/ledger/card", params={**RANGE, "account": "1010", "date_to": "2000-01-01"})) \
        == "validation"
