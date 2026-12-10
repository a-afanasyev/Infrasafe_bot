# ruff: noqa: F811 — фикстуры импортированы из test_operations
"""Данные печатных форм (4.4): приходный ордер (и его сторно) и списания за период по типу."""
from accounting_service.tests.test_operations import (  # noqa: F401 — фикстуры
    EARLY, TODAY, app, cable, client, code, db, ok, posting, receive,
)


def test_receipt_form_and_period_issues(client, cable):
    doc = receive(client, cable["id"], 1, "300.00")
    form = ok(client.get(f"/v1/receipts/{doc['id']}"))
    assert form["warehouse"] == "Основной склад" and len(form["lines"]) == 1
    assert form["lines"][0]["amount"] == "300.00" and form["lines"][0]["unit"]
    reversal = ok(client.post(f"/v1/receipts/{doc['id']}/reverse", json={"reason": "ошибка накладной"}))
    back = ok(client.get(f"/v1/receipts/{reversal['id']}"))["lines"]  # строки исходного, с минусом
    assert back[0]["amount"] == "-300.00" and back[0]["qty"].startswith("-")
    assert code(client.get("/v1/receipts/999999")) == "receipt_not_found"

    receive(client, cable["id"], 1, "100.00")
    ok(client.post("/v1/issues/post", json=posting(cable["id"], 10)))
    ok(client.post("/v1/issues/post", json=posting(cable["id"], 5, doc_type="object", object_kind="yard", reason="клумба", photo_media_ids=[5],
                                              yard_name="Двор 1")))
    period = {"date_from": EARLY.isoformat(), "date_to": TODAY.isoformat()}
    assert len(ok(client.get("/v1/issues", params=period))) == 2
    only = ok(client.get("/v1/issues", params={**period, "doc_type": "request"}))
    assert [i["doc_type"] for i in only] == ["request"] and only[0]["request_number"] == "261210-001"
    both = ok(client.get("/v1/issues", params={**period, "doc_type": ["request", "object"]}))
    assert sorted(i["doc_type"] for i in both) == ["object", "request"]
    assert code(client.get("/v1/issues")) == "validation"
    assert code(client.get("/v1/issues", params={**period, "request_number": "261210-001"})) == "validation"
