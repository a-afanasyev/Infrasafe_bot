"""Справочник единиц измерения и фото позиции."""
# ruff: noqa: F811 — фикстуры импортируются из test_operations
from accounting_service.tests.test_operations import app, client, code, db, ok  # noqa: F401


def _units(client) -> dict[str, dict]:
    return {u["name"]: u for u in ok(client.get("/v1/units"))}


def test_material_units_land_in_catalog_and_rename_rewrites_materials(client):
    category = ok(client.post("/v1/categories", json={"name": "Elektr"}))
    cable = ok(client.post("/v1/materials", json={"name": "Kabel", "category_id": category["id"], "unit": "м",
                                                  "purchase_unit": "бухта", "purchase_factor": "100"}))
    units = _units(client)
    assert {"м", "бухта"} <= set(units)

    renamed = ok(client.put(f"/v1/units/{units['бухта']['id']}", json={"name": "бухта 100 м", "name_uz": "buxta"}))
    assert renamed["name_uz"] == "buxta"
    material = ok(client.get(f"/v1/materials/{cable['id']}"))
    assert (material["unit"], material["purchase_unit"]) == ("м", "бухта 100 м")
    # имя занято другой единицей — отказ, позиции не тронуты
    assert code(client.put(f"/v1/units/{units['м']['id']}", json={"name": "бухта 100 м"})) == "duplicate_name"
    assert ok(client.get(f"/v1/materials/{cable['id']}"))["unit"] == "м"


def test_material_unit_is_trimmed_and_rename_is_audited(client, db):
    from sqlalchemy import select

    from accounting_service.models import AuditLog

    category = ok(client.post("/v1/categories", json={"name": "Elektr"}))
    lamp = ok(client.post("/v1/materials", json={"name": "Lampa", "category_id": category["id"], "unit": " шт "}))
    assert lamp["unit"] == "шт" and list(_units(client)) == ["шт"]
    assert code(client.post("/v1/materials", json={"name": "Rozetka", "category_id": category["id"],
                                                   "unit": "   "})) == "validation"
    ok(client.put(f"/v1/units/{_units(client)['шт']['id']}", json={"name": "дона"}))
    renamed = db.scalars(select(AuditLog.payload).where(AuditLog.action == "unit.renamed")).one()
    assert renamed["old_name"] == "шт" and renamed["material_fields"] == "2"  # unit + purchase_unit


def test_unit_can_be_added_before_use_and_hidden(client):
    unit = ok(client.post("/v1/units", json={"name": "компл"}))
    assert ok(client.put(f"/v1/units/{unit['id']}", json={"name": "компл", "is_active": False}))["is_active"] is False
    assert code(client.post("/v1/units", json={"name": "компл"})) == "duplicate_name"
    assert code(client.post("/v1/units", json={"name": "   "})) == "validation"


def test_material_photo_is_set_and_cleared(client):
    category = ok(client.post("/v1/categories", json={"name": "Elektr"}))
    lamp = ok(client.post("/v1/materials", json={"name": "Lampa", "category_id": category["id"], "unit": "шт"}))
    assert lamp["photo_media_id"] is None
    assert ok(client.put(f"/v1/materials/{lamp['id']}/photo", json={"media_id": 42}))["photo_media_id"] == 42
    # обычная правка карточки фото не стирает
    assert ok(client.put(f"/v1/materials/{lamp['id']}", json={"name": "Lampa LED", "category_id": category["id"],
                                                               "unit": "шт"}))["photo_media_id"] == 42
    assert ok(client.put(f"/v1/materials/{lamp['id']}/photo", json={"media_id": None}))["photo_media_id"] is None
    assert code(client.put("/v1/materials/999/photo", json={"media_id": 1})) == "not_found"
