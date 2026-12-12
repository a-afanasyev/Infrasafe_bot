"""Артикулы позиций: префикс категории (латиницей по-узбекски) + номер (решение владельца 2026-12-12)."""
# ruff: noqa: F811 — фикстуры импортируются из test_operations
from accounting_service.tests.test_operations import app, client, code, ok  # noqa: F401


def _material(client, category_id, name, **extra):
    return client.post("/v1/materials", json={"name": name, "category_id": category_id, "unit": "шт", **extra})


def test_sku_is_prefix_plus_number_per_category(client):
    electric = ok(client.post("/v1/categories", json={"name": "Elektr", "prefix": "el"}))
    assert electric["prefix"] == "EL"
    plumbing = ok(client.post("/v1/categories", json={"name": "Santexnika"}))
    assert ok(_material(client, electric["id"], "Lampa"))["sku"] == "EL-0001"
    assert ok(_material(client, electric["id"], "Rozetka"))["sku"] == "EL-0002"
    # без префикса — «K<id категории>»
    assert ok(_material(client, plumbing["id"], "Kran"))["sku"] == f"K{plumbing['id']}-0001"


def test_manual_sku_is_kept_unique_and_skipped_by_counter(client):
    category = ok(client.post("/v1/categories", json={"name": "Elektr", "prefix": "EL"}))
    assert ok(_material(client, category["id"], "Kabel", sku="EL-0001"))["sku"] == "EL-0001"
    assert ok(_material(client, category["id"], "Lampa"))["sku"] == "EL-0002"  # занятый номер пропущен
    assert code(_material(client, category["id"], "Rozetka", sku="EL-0002")) == "duplicate_name"


def test_manual_sku_is_uppercased_latin_and_unique_regardless_of_case(client):
    category = ok(client.post("/v1/categories", json={"name": "Elektr", "prefix": "EL"}))
    assert ok(_material(client, category["id"], "Kabel", sku="el-0100"))["sku"] == "EL-0100"
    assert code(_material(client, category["id"], "Lampa", sku="El-0100")) == "duplicate_name"
    # кириллическая «Е» выглядит как латинская — такой артикул не принимается
    assert _material(client, category["id"], "Rozetka", sku="ЕL-0100").status_code == 422
    assert _material(client, category["id"], "Vilka", sku="EL 0100").status_code == 422
    assert ok(_material(client, category["id"], "Truba", sku="sup/A-12.5_x"))["sku"] == "SUP/A-12.5_X"


def test_sku_survives_edit_and_category_change(client):
    first = ok(client.post("/v1/categories", json={"name": "Elektr", "prefix": "EL"}))
    second = ok(client.post("/v1/categories", json={"name": "Boshqa", "prefix": "BSH"}))
    lamp = ok(_material(client, first["id"], "Lampa"))
    moved = ok(client.put(f"/v1/materials/{lamp['id']}", json={
        "name": "Lampa LED", "category_id": second["id"], "unit": "шт"}))
    assert moved["sku"] == "EL-0001"


def test_prefix_change_renames_issued_skus_keeping_numbers(client):
    category = ok(client.post("/v1/categories", json={"name": "Elektr"}))
    auto = ok(_material(client, category["id"], "Lampa"))
    manual = ok(_material(client, category["id"], "Kabel", sku="KAB-7"))
    assert auto["sku"] == f"K{category['id']}-0001"
    ok(client.put(f"/v1/categories/{category['id']}", json={"name": "Elektr", "prefix": "EL"}))
    skus = {m["id"]: m["sku"] for m in ok(client.get("/v1/materials"))}
    assert skus == {auto["id"]: "EL-0001", manual["id"]: "KAB-7"}
    assert ok(_material(client, category["id"], "Rozetka"))["sku"] == "EL-0002"


def test_prefix_change_refused_when_new_sku_is_taken(client):
    category = ok(client.post("/v1/categories", json={"name": "Elektr"}))
    ok(_material(client, category["id"], "Lampa"))  # K<id>-0001
    ok(_material(client, category["id"], "Kabel", sku="EL-0001"))
    refused = client.put(f"/v1/categories/{category['id']}", json={"name": "Elektr", "prefix": "EL"})
    assert code(refused) == "duplicate_name"
    assert ok(client.get("/v1/categories"))[0]["prefix"] is None  # отказ целиком, префикс не сменился


def test_prefix_is_unique_latin_and_validated(client):
    ok(client.post("/v1/categories", json={"name": "Elektr", "prefix": "EL"}))
    assert code(client.post("/v1/categories", json={"name": "Elektronika", "prefix": "el"})) == "duplicate_name"
    assert client.post("/v1/categories", json={"name": "X", "prefix": "E-L"}).status_code == 422
    assert client.post("/v1/categories", json={"name": "Y", "prefix": "ЭЛ"}).status_code == 422  # только латиница
    # «K<число>» — автоматический префикс категорий без своего: свой такой совпал бы с чужими артикулами
    assert code(client.post("/v1/categories", json={"name": "Z", "prefix": "k12"})) == "prefix_reserved"
    assert ok(client.post("/v1/categories", json={"name": "Kran", "prefix": "KR"}))["prefix"] == "KR"
