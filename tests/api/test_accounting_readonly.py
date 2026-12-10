"""4.5: бухгалтер читает «Контроль платежей» и «Адреса», но не меняет их; заявка — без жителя (Р49)."""
import contextlib
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from uk_management_bot.config.settings import settings
from uk_management_bot.database.models.request import Request
from uk_management_bot.database.models.user import User

pytestmark = pytest.mark.asyncio
ADDR = "/api/v2/addresses"
PAY = "/api/v2/payment-control"


@contextlib.asynccontextmanager
async def acting_as(user):
    from uk_management_bot.api.dependencies import get_current_user
    from uk_management_bot.api.main import app
    previous = app.dependency_overrides.get(get_current_user)
    app.dependency_overrides[get_current_user] = lambda: user
    try:
        yield
    finally:
        app.dependency_overrides[get_current_user] = previous


async def _user(db_session, uid, roles):
    user = User(id=uid, telegram_id=70000 + uid, first_name="Анна", last_name="Ким", roles=roles,
                active_role="executor", status="approved")
    db_session.add(user)
    await db_session.commit()
    return user


@pytest_asyncio.fixture
async def people(db_session):
    return {name: await _user(db_session, uid, roles) for name, uid, roles in (
        ("accountant", 801, '["material_accountant"]'), ("inspector", 802, '["inspector"]'),
        ("director", 803, '["director"]'), ("executor", 804, '["executor"]'))}


@pytest_asyncio.fixture
async def apartment(client):
    yard = (await client.post(f"{ADDR}/yards", json={"name": "Двор учёта"})).json()
    building = (await client.post(f"{ADDR}/buildings", json={"yard_id": yard["id"], "address": "ул. Учётная 1"})).json()
    return (await client.post(f"{ADDR}/apartments", json={
        "building_id": building["id"], "apartment_number": "5", "account_number": "77001",
        "description": "бабушка, звонить сыну"})).json()


async def test_accountant_reads_payments_but_cannot_change(client, people, monkeypatch):
    from uk_management_bot.api.payment_control import router as module
    monkeypatch.setattr(module, "service_request", AsyncMock(return_value={"ok": True}))
    async with acting_as(people["accountant"]):
        assert (await client.get(f"{PAY}/imports")).status_code == 200
        assert (await client.get(f"{PAY}/imports/3")).status_code == 200
        assert (await client.post(f"{PAY}/account", json={"account_number": "77001"})).status_code == 200
        assert (await client.post(f"{PAY}/accounts/balances", json={"account_numbers": ["77001"]})).status_code == 200
        assert (await client.post(f"{PAY}/imports/3/activate")).status_code == 403
        assert (await client.post(f"{PAY}/imports/3/deactivate", json={"reason": "не тот файл"})).status_code == 403
        preview = await client.post(f"{PAY}/imports/preview", files={"file": ("x.csv", b"1")},
                                    data={"kind": "balances", "as_of": "2026-11-01", "source": "Accounting"})
        assert preview.status_code == 403
    for who in ("director", "inspector"):
        async with acting_as(people[who]):
            assert (await client.get(f"{PAY}/imports")).status_code == 403
            assert (await client.get(f"{PAY}/apartments/1")).status_code == 403


async def test_addresses_read_only_and_account_number_only_for_payments(client, people, apartment):
    building_id = apartment["building_id"]
    async with acting_as(people["accountant"]):
        assert (await client.get(f"{ADDR}/stats")).status_code == 200
        assert (await client.get(f"{ADDR}/buildings")).status_code == 200
        listed = (await client.get(f"{ADDR}/buildings/{building_id}/apartments")).json()
        assert listed[0]["account_number"] == "77001"
        assert listed[0]["description"] is None  # свободный текст квартиры — только manage (Р49)
        # неактивные — только правке справочника
        assert (await client.patch(f"{ADDR}/apartments/{apartment['id']}", json={"is_active": False})).status_code == 403
        assert (await client.get(f"{ADDR}/apartments/all")).json()[0]["account_number"] == "77001"
        for method, path, body in (("post", "/yards", {"name": "Новый двор"}),
                                   ("patch", f"/apartments/{apartment['id']}", {"area": 50}),
                                   ("delete", f"/apartments/{apartment['id']}", None)):
            response = await client.request(method.upper(), ADDR + path, json=body)
            assert response.status_code == 403, (method, path)
        # жители квартиры, владельцы лицевых счетов и модерация — только manage (Р49)
        assert (await client.get(f"{ADDR}/apartments/{apartment['id']}")).status_code == 403
        assert (await client.get(f"{ADDR}/account-owners/summary")).status_code == 403
        assert (await client.get(f"{ADDR}/moderation")).status_code == 403
    async with acting_as(people["inspector"]):  # дома — да, квартиры — нет
        assert (await client.get(f"{ADDR}/buildings")).status_code == 200
        assert (await client.get(f"{ADDR}/apartments/all")).status_code == 403
    await client.patch(f"{ADDR}/apartments/{apartment['id']}", json={"is_active": False})  # менеджер
    full = (await client.get(f"{ADDR}/apartments/all", params={"include_inactive": True})).json()
    assert full and full[0]["description"] == "бабушка, звонить сыну"
    async with acting_as(people["accountant"]):
        for path in ("/apartments/all", f"/buildings/{building_id}/apartments"):
            assert (await client.get(ADDR + path, params={"include_inactive": True})).json() == [], path
    async with acting_as(people["director"]):
        assert (await client.get(f"{ADDR}/buildings")).status_code == 403


async def test_request_card_without_resident(client, people, db_session, db_session_factory, monkeypatch, manager_user):
    from uk_management_bot.api.accounting import router as accounting_router
    monkeypatch.setattr(settings, "ACCOUNTING_MODE", "live")
    monkeypatch.setattr(accounting_router, "AsyncSessionLocal", db_session_factory)
    db_session.add(Request(request_number="261201-001", user_id=manager_user.id, category="plumbing",
                           description="Течёт кран, звоните +998 90 123-45-67", status="Выполнена", urgency="low",
                           address="ул. Учётная 1, кв. 5", executor_id=people["executor"].id))
    await db_session.commit()
    for who in ("accountant", "director"):
        async with acting_as(people[who]):
            card = await client.get("/api/v2/accounting/requests/261201-001")
            assert card.status_code == 200, card.text
            body = card.json()
            assert "123-45-67" not in body["description"] and body["executor_name"] == "Анна Ким"
            assert not {"user_id", "phone", "applicant_name", "first_name"} & set(body)
    async with acting_as(people["accountant"]):
        assert (await client.get("/api/v2/accounting/requests/000000-000")).status_code == 404
    async with acting_as(people["executor"]):
        assert (await client.get("/api/v2/accounting/requests/261201-001")).status_code == 403
