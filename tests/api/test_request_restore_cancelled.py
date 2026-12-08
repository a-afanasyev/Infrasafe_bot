"""Возврат отменённой заявки в работу (ADMIN_RESTORE, решение владельца 2026-11-23).

Дашборд шлёт обычный ``PATCH {status: «В работе», executor_id}``; движок сам
выбирает ADMIN_RESTORE — единственное действие с выходом из «Отменена». Его
может только суперадмин (telegram_id в ADMIN_USER_IDS), обычный менеджер — нет.
"""
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from sqlalchemy import select

import uk_management_bot.api.requests.router as req_router
from uk_management_bot.api.dependencies import get_current_user
from uk_management_bot.api.main import app
from uk_management_bot.config.settings import settings
from uk_management_bot.database.models.request import Request
from uk_management_bot.database.models.request_assignment import RequestAssignment
from uk_management_bot.database.models.user import User

URL = "/api/v2/requests/261110-018"
NUMBER = "261110-018"


@pytest_asyncio.fixture
async def executor_user(db_session):
    u = User(telegram_id=779101, username="exec", first_name="Exec", last_name="T",
             roles='["executor"]', status="approved")
    db_session.add(u)
    await db_session.commit()
    await db_session.refresh(u)
    return u


@pytest_asyncio.fixture
async def cancelled(db_session, executor_user):
    owner = User(telegram_id=779102, username="appl", first_name="Appl", last_name="T",
                 roles='["applicant"]', status="approved")
    db_session.add(owner)
    await db_session.flush()
    db_session.add(Request(request_number=NUMBER, user_id=owner.id, category="plumbing",
                           description="течёт", status="Отменена", urgency="low",
                           executor_id=executor_user.id))
    db_session.add(RequestAssignment(request_number=NUMBER, assignment_type="individual",
                                     executor_id=executor_user.id, status="cancelled",
                                     created_by=owner.id))
    await db_session.commit()


@pytest.fixture(autouse=True)
def _quiet(monkeypatch, db_session_factory):
    # run_command_async открывает свою сессию — на тестовую базу (образец: test_idor_matrix).
    monkeypatch.setattr(req_router, "AsyncSessionLocal", db_session_factory)
    monkeypatch.setattr(req_router, "publish_request_event", AsyncMock())
    monkeypatch.setattr(req_router, "dispatch_notify_intents_detached", AsyncMock())


@pytest.mark.asyncio
async def test_superadmin_restores_cancelled_request(client, db_session, manager_user,
                                                    executor_user, cancelled, monkeypatch):
    monkeypatch.setattr(settings, "ADMIN_USER_IDS", [manager_user.telegram_id])
    app.dependency_overrides[get_current_user] = lambda: manager_user
    executor_id = executor_user.id

    r = await client.patch(URL, json={"status": "В работе", "executor_id": executor_id})

    assert r.status_code == 200, r.text
    assert r.json()["status"] == "В работе"
    db_session.expire_all()
    req = (await db_session.execute(select(Request).where(Request.request_number == NUMBER))).scalar_one()
    assert (req.status, req.executor_id) == ("В работе", executor_id)
    active = (await db_session.execute(select(RequestAssignment).where(
        RequestAssignment.request_number == NUMBER, RequestAssignment.status == "active"))).scalars().all()
    assert [a.executor_id for a in active] == [executor_id]


@pytest.mark.asyncio
async def test_plain_manager_cannot_restore(client, db_session, manager_user, executor_user,
                                            cancelled, monkeypatch):
    monkeypatch.setattr(settings, "ADMIN_USER_IDS", [])
    app.dependency_overrides[get_current_user] = lambda: manager_user

    r = await client.patch(URL, json={"status": "В работе", "executor_id": executor_user.id})

    assert r.status_code in (403, 422), r.text
    db_session.expire_all()
    req = (await db_session.execute(select(Request).where(Request.request_number == NUMBER))).scalar_one()
    assert req.status == "Отменена"


@pytest.mark.asyncio
async def test_restore_without_executor_is_rejected(client, db_session, manager_user, cancelled, monkeypatch):
    monkeypatch.setattr(settings, "ADMIN_USER_IDS", [manager_user.telegram_id])
    app.dependency_overrides[get_current_user] = lambda: manager_user

    r = await client.patch(URL, json={"status": "В работе"})

    assert r.status_code == 422, r.text


@pytest.mark.asyncio
async def test_restore_to_non_executor_is_rejected(client, db_session, manager_user, cancelled, monkeypatch):
    """Исполнитель проверяется тем же каноном, что при назначении: житель не годится."""
    monkeypatch.setattr(settings, "ADMIN_USER_IDS", [manager_user.telegram_id])
    app.dependency_overrides[get_current_user] = lambda: manager_user
    resident = User(telegram_id=779103, username="res", first_name="Res", last_name="T",
                    roles='["applicant"]', status="approved")
    db_session.add(resident)
    await db_session.commit()

    r = await client.patch(URL, json={"status": "В работе", "executor_id": resident.id})

    assert r.status_code in (409, 422), r.text
    db_session.expire_all()
    req = (await db_session.execute(select(Request).where(Request.request_number == NUMBER))).scalar_one()
    assert req.status == "Отменена"


@pytest.mark.asyncio
async def test_second_restore_is_rejected(client, db_session, manager_user, executor_user,
                                          cancelled, monkeypatch):
    """Двойное нажатие / гонка: второй возврат видит «В работе», а не «Отменена»."""
    monkeypatch.setattr(settings, "ADMIN_USER_IDS", [manager_user.telegram_id])
    app.dependency_overrides[get_current_user] = lambda: manager_user
    body = {"status": "В работе", "executor_id": executor_user.id}

    first = await client.patch(URL, json=body)
    second = await client.patch(URL, json=body)

    assert first.status_code == 200, first.text
    assert second.status_code != 200 or second.json()["status"] == "В работе", second.text
    db_session.expire_all()
    active = (await db_session.execute(select(RequestAssignment).where(
        RequestAssignment.request_number == NUMBER, RequestAssignment.status == "active"))).scalars().all()
    assert len(active) == 1


@pytest.mark.asyncio
async def test_profile_exposes_restore_action_only_to_superadmin(client, manager_user, monkeypatch):
    app.dependency_overrides[get_current_user] = lambda: manager_user
    monkeypatch.setattr(settings, "ADMIN_USER_IDS", [])
    plain = (await client.get("/api/v2/profile")).json()
    monkeypatch.setattr(settings, "ADMIN_USER_IDS", [manager_user.telegram_id])
    superadmin = (await client.get("/api/v2/profile")).json()
    assert "requests.restore_cancelled" not in plain["actions"]
    assert "requests.restore_cancelled" in superadmin["actions"]
