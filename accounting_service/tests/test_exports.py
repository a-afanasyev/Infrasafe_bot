# ruff: noqa: F811 — фикстуры импортированы из test_operations
"""Выгрузка в «PROFK Учёт» (4.3): только закрытый месяц, версия после переоткрытия, реестр приходов для ЭСФ."""
from accounting_service.tests.test_operations import (  # noqa: F401 — фикстуры
    TODAY, app, cable, client, code, db, ok, posting,
)
from accounting_service.tests.test_periods import PREV

MONTH = PREV.replace(day=1).isoformat()


def _receipt(client, cable, supplier_id, number, amount="1000"):
    return ok(client.post("/v1/receipts", json={
        "doc_date": PREV.isoformat(), "attachment_media_ids": [11], "supplier_id": supplier_id, "doc_number": number,
        "lines": [{"material_id": cable["id"], "qty": "100", "amount": amount}]}))


def test_export_versions_and_esf_register(client, cable):
    supplier = ok(client.post("/v1/suppliers", json={"name": "ООО Свет", "inn": "301234567"}))
    _receipt(client, cable, supplier["id"], "СФ-1")
    wrong = _receipt(client, cable, supplier["id"], "СФ-2", "500")
    ok(client.post(f"/v1/receipts/{wrong['id']}/reverse", json={"reason": "дубль накладной"}))
    assert code(client.post("/v1/exports", json={"month": MONTH})) == "period_not_closed"

    ok(client.post("/v1/periods/close", json={"month": MONTH}))
    first = ok(client.post("/v1/exports", json={"month": MONTH}))
    assert first["version"] == 1 and len(first["entries"]) == 3  # два прихода и сторно второго
    assert [(r["doc_number"], r["supplier_inn"], r["amount"]) for r in first["receipts"]] == [
        ("СФ-1", "301234567", "1000.00"), ("СФ-2", "301234567", "500.00"), ("СФ-2", "301234567", "-500.00")]
    assert ok(client.post("/v1/exports", json={"month": MONTH}))["version"] == 1  # без изменений — та же версия

    ok(client.post("/v1/periods/reopen", json={"month": MONTH, "reason": "правка прихода"}))
    assert code(client.post("/v1/exports", json={"month": MONTH})) == "period_not_closed"
    ok(client.post("/v1/periods/close", json={"month": MONTH}))
    assert ok(client.post("/v1/exports", json={"month": MONTH}))["version"] == 2
    assert [b["version"] for b in ok(client.get("/v1/exports"))] == [2, 1]

    register = ok(client.get("/v1/reports/receipts", params={"date_from": MONTH, "date_to": TODAY.isoformat()}))
    assert sum(float(r["amount"]) for r in register) == 1000
