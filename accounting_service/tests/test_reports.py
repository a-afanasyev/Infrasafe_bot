# ruff: noqa: F811 — фикстуры импортированы из test_operations
"""Отчёты (4.6): оборотка сходится со складом, сторно вычитается на свою дату, разрезы расхода."""
from decimal import Decimal as D

from accounting_service.tests.test_operations import (  # noqa: F401 — фикстуры
    EARLY, LATE, TODAY, app, cable, client, code, db, ok, posting, receive,
)


def _issue_id(client, doc_type):
    period = {"date_from": EARLY.isoformat(), "date_to": TODAY.isoformat(), "doc_type": doc_type}
    return ok(client.get("/v1/issues", params=period))[0]["id"]


def _turnover(client, date_from, date_to):
    return ok(client.get("/v1/reports/turnover", params={"date_from": date_from.isoformat(),
                                                         "date_to": date_to.isoformat()}))


def test_turnover_consumption_and_request_costs(client, cable):
    receive(client, cable["id"], 1, "300.00")                  # 100 м на 300
    wrong = receive(client, cable["id"], 1, "100.00")          # 100 м на 100 — сторно
    ok(client.post(f"/v1/receipts/{wrong['id']}/reverse", json={"reason": "дубль"}))
    ok(client.post("/v1/issues/post", json=posting(cable["id"], 10)))  # 30.00 на заявку
    ok(client.post("/v1/issues/post", json=posting(cable["id"], 5, doc_type="object", object_kind="yard",
                                                   reason="клумба", photo_media_ids=[5], yard_name="Двор 1")))
    ok(client.post(f"/v1/issues/{_issue_id(client, 'object')}/reverse", json={"reason": "не туда"}))

    row = _turnover(client, EARLY, TODAY)[0]
    assert (D(row["opening_qty"]), D(row["in_qty"]), D(row["out_qty"]), D(row["closing_qty"])) == (0, 100, 10, 90)
    assert (D(row["in_amount"]), D(row["out_amount"]), D(row["closing_amount"])) == (300, 30, 270)
    stock = ok(client.get("/v1/stock"))[0]
    assert (D(stock["qty"]), D(stock["amount"])) == (D(row["closing_qty"]), D(row["closing_amount"]))

    # сторно в открытом месяце — датой исходного: приход-дубль снят в EARLY, object-расход — в LATE
    tail = _turnover(client, LATE, TODAY)[0]
    assert (D(tail["opening_qty"]), D(tail["opening_amount"])) == (100, 300)
    assert (D(tail["in_qty"]), D(tail["out_qty"]), D(tail["out_amount"])) == (0, 10, 30)
    assert (D(tail["closing_qty"]), D(tail["closing_amount"])) == (90, 270)

    period = {"date_from": EARLY.isoformat(), "date_to": TODAY.isoformat()}
    by_category = ok(client.get("/v1/reports/consumption", params={**period, "group": "category"}))
    assert [(r["key"], D(r["amount"]), r["requests"]) for r in by_category] == [("Электрика", 30, 1)]
    by_object = ok(client.get("/v1/reports/consumption", params={**period, "group": "object"}))
    assert all(r["key"] != "Двор 1" for r in by_object)          # списано и сторнировано — ноль, строки нет
    assert client.get("/v1/reports/consumption", params={**period, "group": "price"}).status_code == 422
    assert code(client.get("/v1/reports/turnover", params={"date_from": TODAY.isoformat(),
                                                           "date_to": EARLY.isoformat()})) == "validation"

    costs = ok(client.post("/v1/reports/request-costs", json={"request_numbers": ["261210-001", "261210-999"]},
                           headers={"X-Actor-Id": "0", "X-Actor-Name": "%D0%B0"}))  # автор аналитики ядра
    assert costs == {"261210-001": "30.00"}                      # object-списание заявки не в себестоимости


def test_executor_signals_waste_and_no_photo_shares(client, cable):
    """H2 (5.2): доли по исполнителю за вычетом сторно; «без фото» — только у списаний без заявки."""
    receive(client, cable["id"], 1, "300.00")                     # 3.00 за метр
    who = {"executor_name": "Иванов"}
    ok(client.post("/v1/issues/post", json=posting(cable["id"], 10, **who)))                   # 30 по заявке
    ok(client.post("/v1/issues/post", json=posting(cable["id"], 10, doc_type="waste", photo_media_ids=[1], **who)))
    no_photo = ok(client.post("/v1/issues/post", json=posting(cable["id"], 5, doc_type="object", object_kind="general",
                                                              reason="щиток", no_photo_reason="сел телефон", **who)))
    ok(client.post("/v1/issues/post", json=posting(cable["id"], 5, doc_type="object", object_kind="general",
                                                   reason="щиток", photo_media_ids=[2], **who)))
    ok(client.post(f"/v1/issues/{no_photo['issues'][0]['issue_id']}/reverse", json={"reason": "не туда"}))
    rows = ok(client.get("/v1/reports/executor-signals",
                         params={"date_from": EARLY.isoformat(), "date_to": TODAY.isoformat()}))
    (row,) = [r for r in rows if r["executor"] == "Иванов"]
    assert (D(row["amount"]), D(row["waste_amount"])) == (75, 30)
    assert (row["own_issues"], row["no_photo_issues"]) == (2, 0)  # waste + object с фото; без фото — сторно
    assert code(client.get("/v1/reports/executor-signals",
                           params={"date_from": TODAY.isoformat(), "date_to": EARLY.isoformat()})) == "validation"
