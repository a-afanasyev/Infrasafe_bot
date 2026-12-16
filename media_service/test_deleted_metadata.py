"""A12-P3-01: метаданные удалённого файла не отдаются.

`GET /{id}`, `/{id}/url` и `/telegram/{file_id}` отдавали строку любого статуса —
в т. ч. `deleted` (имя, размер, номер заявки). Байты уже были закрыты
(`_is_servable`). `deleting/archiving/archived` остаются видимы: по ним
access-api отличает переходное состояние от «файла нет» (retention).
Удалённая строка по telegram_file_id — 404 сразу, без похода в Telegram API.
"""
import uuid
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest


def _row(status: str) -> tuple[int, str]:
    from app.db.database import SessionLocal
    from app.models.media import MediaFile

    fid = f"TG-{uuid.uuid4().hex[:10]}"
    db = SessionLocal()
    try:
        mf = MediaFile(telegram_channel_id=-1, telegram_message_id=1,
                       telegram_file_id=fid, file_type="photo",
                       original_filename="a.png", file_size=1, mime_type="image/png",
                       request_number="250101-782", uploaded_by_user_id=1,
                       category="request_photo", tags=[], upload_source="api", status=status)
        db.add(mf)
        db.commit()
        return mf.id, fid
    finally:
        db.close()


async def _get(path: str, storage) -> httpx.Response:
    from app.api.v1.media import get_storage_service
    from app.main import app

    app.dependency_overrides[get_storage_service] = lambda: storage
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            return await c.get(path, headers={"X-API-Key": "testkey"})
    finally:
        app.dependency_overrides.pop(get_storage_service, None)


def _storage():
    s = MagicMock()
    s.telegram.get_file = AsyncMock(return_value=MagicMock(file_unique_id="u", file_size=1, file_path="p"))
    return s


@pytest.mark.asyncio
@pytest.mark.parametrize("tpl", ["/api/v1/media/{id}", "/api/v1/media/{id}/url", "/api/v1/media/telegram/{fid}"])
async def test_deleted_file_metadata_is_404(tpl):
    media_id, fid = _row("deleted")
    storage = _storage()
    resp = await _get(tpl.format(id=media_id, fid=fid), storage)
    assert resp.status_code == 404, resp.text
    storage.telegram.get_file.assert_not_awaited()  # удалённое не «находится» через Telegram


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["deleting", "archiving", "archived"])
async def test_transient_statuses_stay_visible_for_retention(status):
    media_id, _ = _row(status)
    resp = await _get(f"/api/v1/media/{media_id}", _storage())
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == status
