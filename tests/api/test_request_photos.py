"""PR 0.5 (N7): удаление и замена фото работ.

Менеджер — любое фото работ; мастер — своё и до выполнения (Р28); в
выполненной заявке последнее фото обязательной группы — только заменой (Р47);
чужой media_id — 404; опубликованное — отказ. media-service МОКается.
"""
import io
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
from sqlalchemy import select

import uk_management_bot.services.request_photos as photos
from uk_management_bot.api.dependencies import get_current_user
from uk_management_bot.api.main import app
from uk_management_bot.database.models.audit import AuditLog
from uk_management_bot.database.models.request import Request
from uk_management_bot.database.models.user import User
from uk_management_bot.utils import constants as C

NUMBER = "261209-050"
URL = f"/api/v2/requests/{NUMBER}/photos"
JPEG = b"\xff\xd8\xff\xe0" + b"0" * 64
EXECUTOR_ID, OTHER_ID = 61, 62


def _item(media_id, category, uploaded_by):
    return {"id": media_id, "category": category, "file_type": "photo",
            "uploaded_by_user_id": uploaded_by}


@pytest_asyncio.fixture
async def world(db_session, manager_user, monkeypatch):
    for uid in (EXECUTOR_ID, OTHER_ID):
        db_session.add(User(id=uid, telegram_id=80000 + uid, first_name=f"E{uid}",
                            roles='["executor"]', active_role="executor", status="approved"))
    db_session.add(Request(
        request_number=NUMBER, user_id=manager_user.id, category="plumbing",
        description="течёт кран", status=C.REQUEST_STATUS_IN_PROGRESS, urgency="low",
        executor_id=EXECUTOR_ID, assignment_type="individual"))
    await db_session.commit()

    media = MagicMock()
    media.get_request_media = AsyncMock(return_value=[
        _item(1, "before_photo", EXECUTOR_ID),
        _item(2, "completion_photo", EXECUTOR_ID),
        _item(3, "completion_photo", manager_user.id),
        _item(4, "request_photo", manager_user.id),
    ])
    media.archive_media = AsyncMock(return_value=200)
    monkeypatch.setattr(photos, "get_media_client", lambda: media)
    upload = AsyncMock(return_value=77)
    monkeypatch.setattr(photos, "upload_executor_photo", upload)
    return {"media": media, "upload": upload}


async def _act_as(db_session, uid):
    user = await db_session.get(User, uid)
    app.dependency_overrides[get_current_user] = lambda: user


async def _set_status(db_session, status):
    (await db_session.get(Request, NUMBER)).status = status
    await db_session.commit()


def _delete(client, media_id, reason="снято не то место"):
    return client.delete(f"{URL}/{media_id}", params={"reason": reason})


@pytest.mark.asyncio
async def test_manager_deletes_any_work_photo_with_reason_and_audit(client, world, db_session):
    r = await _delete(client, 2)

    assert r.status_code == 204, r.text
    world["media"].archive_media.assert_awaited_once_with(2, "снято не то место")
    log = (await db_session.execute(
        select(AuditLog).where(AuditLog.action == "request.photo_removed"))).scalar_one()
    assert log.details == {"request_number": NUMBER, "media_id": 2,
                           "category": "completion_photo", "reason": "снято не то место"}


@pytest.mark.asyncio
async def test_reason_is_required(client, world):
    r = await client.delete(f"{URL}/2")
    assert r.status_code == 422, r.text
    world["media"].archive_media.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("media_id", [4, 999])
async def test_not_a_work_photo_of_this_request_is_404(client, world, media_id):
    """Фото жителя и чужой media_id неотличимы от несуществующего."""
    r = await _delete(client, media_id)
    assert r.status_code == 404 and r.json()["detail"] == "photo_not_found", r.text
    world["media"].archive_media.assert_not_awaited()


@pytest.mark.asyncio
async def test_executor_deletes_own_photo_before_completion(client, world, db_session):
    await _act_as(db_session, EXECUTOR_ID)
    assert (await _delete(client, 1)).status_code == 204


@pytest.mark.asyncio
async def test_executor_cannot_delete_managers_photo(client, world, db_session):
    await _act_as(db_session, EXECUTOR_ID)
    r = await _delete(client, 3)
    assert r.status_code == 403 and r.json()["detail"] == "not_allowed", r.text
    world["media"].archive_media.assert_not_awaited()


@pytest.mark.asyncio
async def test_executor_cannot_delete_after_completion(client, world, db_session):
    await _set_status(db_session, C.REQUEST_STATUS_EXECUTED)
    await _act_as(db_session, EXECUTOR_ID)
    r = await _delete(client, 1)
    assert r.status_code == 409 and r.json()["detail"] == "invalid_status", r.text


@pytest.mark.asyncio
async def test_foreign_executor_has_no_access(client, world, db_session):
    await _act_as(db_session, OTHER_ID)
    assert (await _delete(client, 1)).status_code == 403
    world["media"].archive_media.assert_not_awaited()


@pytest.mark.asyncio
async def test_foreign_executor_cannot_replace(client, world, db_session):
    await _act_as(db_session, OTHER_ID)
    r = await client.put(f"{URL}/1", data={"reason": "заменить"},
                         files={"photo": ("p.jpg", io.BytesIO(JPEG), "image/jpeg")})
    assert r.status_code == 403, r.text
    world["upload"].assert_not_awaited()


@pytest.mark.asyncio
async def test_last_required_photo_of_done_request_only_by_replacement(
        client, world, db_session, monkeypatch):
    monkeypatch.setattr(photos.settings, "PHOTO_RULES_ENABLED", True)
    await _set_status(db_session, C.REQUEST_STATUS_EXECUTED)

    r = await _delete(client, 1)  # единственное фото «до»
    assert r.status_code == 409 and r.json()["detail"] == "last_required_photo", r.text
    assert (await _delete(client, 2)).status_code == 204  # «после» два — одно можно

    r = await client.put(f"{URL}/1", data={"reason": "заменить"},
                         files={"photo": ("p.jpg", io.BytesIO(JPEG), "image/jpeg")})
    assert r.status_code == 200 and r.json() == {"media_id": 77}, r.text
    assert world["upload"].await_args.kwargs["category"] == "before_photo"
    world["media"].archive_media.assert_awaited_with(1, "заменить")


@pytest.mark.asyncio
async def test_published_photo_is_refused(client, world):
    world["media"].archive_media.return_value = 409
    r = await _delete(client, 2)
    assert r.status_code == 409 and r.json()["detail"] == "photo_published", r.text


@pytest.mark.asyncio
async def test_replace_with_same_file_keeps_old_photo(client, world):
    """Контроль повторов вернул ту же запись — старое фото не архивируется."""
    world["upload"].return_value = 2
    r = await client.put(f"{URL}/2", data={"reason": "заменить"},
                         files={"photo": ("p.jpg", io.BytesIO(JPEG), "image/jpeg")})
    assert r.status_code == 409 and r.json()["detail"] == "same_photo", r.text
    world["media"].archive_media.assert_not_awaited()


@pytest.mark.asyncio
async def test_media_service_down_is_503(client, world):
    world["media"].get_request_media.side_effect = ConnectionError("boom")
    r = await _delete(client, 2)
    assert r.status_code == 503 and r.json()["detail"] == "media_unavailable", r.text
