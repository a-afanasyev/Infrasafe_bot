"""Запрос жителя на удаление данных → решение менеджера (A12-03).

Житель просит в боте (сервис `create_request`), менеджер подтверждает или
отклоняет в «Жителях»: /api/v2/residents/deletion-requests.
"""
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

import uk_management_bot.api.residents.deletion as deletion_api
from uk_management_bot.api.dependencies import get_current_user
from uk_management_bot.api.main import app
from uk_management_bot.database.models.data_deletion_request import DataDeletionRequest
from uk_management_bot.database.models.request import Request
from uk_management_bot.database.models.user import User
from uk_management_bot.services.residents import deletion_requests as svc

pytestmark = pytest.mark.asyncio
EP = "/api/v2/residents/deletion-requests"


@pytest.fixture(autouse=True)
def _no_side_effects(monkeypatch):
    sent = AsyncMock()
    monkeypatch.setattr(deletion_api.telegram_send, "send_message", sent)
    monkeypatch.setattr(deletion_api.anonymization, "cleanup_after_commit", AsyncMock())
    return sent


async def _request(db, user_id, number, status):
    db.add(Request(request_number=number, user_id=user_id, category="plumbing",
                   description="x", status=status, urgency="low"))
    await db.commit()


# ───────────── житель создаёт запрос ─────────────

async def test_resident_creates_request(db_session, resident_user):
    await _request(db_session, resident_user.id, "261209-101", "Принято")  # закрытая не мешает
    req = await svc.create_request(db_session, resident_user)
    assert req.status == "pending" and req.user_id == resident_user.id


@pytest.mark.parametrize("roles,code", [('["applicant", "executor"]', svc.STAFF),
                                        ('["manager"]', svc.STAFF)])
async def test_staff_refused(db_session, roles, code):
    u = User(telegram_id=771201, roles=roles, status="approved")
    db_session.add(u)
    await db_session.commit()
    with pytest.raises(svc.DeletionRefused) as e:
        await svc.create_request(db_session, u)
    assert e.value.code == code


async def test_open_request_refused(db_session, resident_user):
    await _request(db_session, resident_user.id, "261209-102", "В работе")
    with pytest.raises(svc.DeletionRefused) as e:
        await svc.create_request(db_session, resident_user)
    assert e.value.code == svc.OPEN_REQUESTS


async def test_second_pending_refused(db_session, resident_user):
    await svc.create_request(db_session, resident_user)
    with pytest.raises(svc.DeletionRefused) as e:
        await svc.create_request(db_session, resident_user)
    assert e.value.code == svc.ALREADY_PENDING


# ───────────── менеджер решает ─────────────

async def test_list_shows_pending_with_due_date(client, db_session, resident_user):
    await svc.create_request(db_session, resident_user)
    r = await client.get(EP)
    assert r.status_code == 200, r.text
    [item] = r.json()
    assert item["user_id"] == resident_user.id and item["name"] == "Resident User"
    assert item["due_at"] and item["open_requests"] == 0


async def test_approve_anonymizes_and_notifies_old_telegram_id(
        client, db_session, resident_user, manager_user, _no_side_effects):
    uid, mid = resident_user.id, manager_user.id
    req = await svc.create_request(db_session, resident_user)

    r = await client.post(f"{EP}/{req.id}/approve")

    assert r.status_code == 200, r.text
    db_session.expire_all()
    u = (await db_session.execute(select(User).where(User.id == uid))).scalar_one()
    assert u.telegram_id == -uid and u.phone is None and u.status == "deleted"
    row = (await db_session.execute(select(DataDeletionRequest))).scalar_one()
    assert (row.status, row.decided_by) == ("approved", mid)
    assert _no_side_effects.await_args.args[0] == 888888  # прежний Telegram ID жителя


async def test_reject_keeps_profile_and_tells_reason(client, db_session, resident_user,
                                                     _no_side_effects):
    uid = resident_user.id
    req = await svc.create_request(db_session, resident_user)

    r = await client.post(f"{EP}/{req.id}/reject", json={"reason": "есть долг по оплате"})

    assert r.status_code == 200, r.text
    db_session.expire_all()
    u = (await db_session.execute(select(User).where(User.id == uid))).scalar_one()
    assert u.telegram_id == 888888 and u.status == "approved"
    assert "есть долг по оплате" in _no_side_effects.await_args.args[1]


async def test_second_decision_is_404(client, db_session, resident_user):
    req = await svc.create_request(db_session, resident_user)
    assert (await client.post(f"{EP}/{req.id}/approve")).status_code == 200
    assert (await client.post(f"{EP}/{req.id}/approve")).status_code == 404


async def test_request_opened_after_ask_blocks_approve(client, db_session, resident_user):
    uid = resident_user.id
    req = await svc.create_request(db_session, resident_user)
    await _request(db_session, uid, "261209-103", "Новая")

    r = await client.post(f"{EP}/{req.id}/approve")

    assert r.status_code == 409 and r.json()["detail"]["code"] == svc.OPEN_REQUESTS
    db_session.expire_all()
    u = (await db_session.execute(select(User).where(User.id == uid))).scalar_one()
    assert u.telegram_id == 888888  # не обезличен


async def test_resident_cannot_decide(client, db_session, resident_user):
    req = await svc.create_request(db_session, resident_user)
    app.dependency_overrides[get_current_user] = lambda: resident_user
    assert (await client.get(EP)).status_code == 403
    assert (await client.post(f"{EP}/{req.id}/approve")).status_code == 403
