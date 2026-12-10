"""Контроль повторов фото работ (материалы v2, этап 0, N12).

- тот же файл в ту же заявку и группу → прежняя запись, в канал второй раз не
  уходит (повтор после потерянного ответа);
- тот же файл в другую заявку или другую группу → 409 `duplicate_photo`;
- две одновременные загрузки одного файла → одна запись (уникальный индекс);
- архивная запись повтор не блокирует; фото жителя и выключенный флаг — как раньше.

Telegram МОКается (access_test_utils.FakeTelegram).
"""
import uuid

import pytest
from fastapi.testclient import TestClient

from access_test_utils import FakeTelegram, make_fake_message

KEY = {"X-API-Key": "testkey"}


def _png() -> bytes:
    """Уникальные байты на тест: sqlite-файл общий на весь прогон."""
    return b"\x89PNG\r\n\x1a\n" + uuid.uuid4().bytes * 2


@pytest.fixture
def client_and_telegram(monkeypatch):
    from app.main import app
    from app.api.v1.media import get_storage_service
    from app.core.config import settings
    from app.services.media_storage import MediaStorageService

    monkeypatch.setattr(settings, "photo_dedup_enabled", True)
    svc = MediaStorageService.__new__(MediaStorageService)
    svc.telegram = FakeTelegram()
    app.dependency_overrides[get_storage_service] = lambda: svc
    try:
        with TestClient(app) as c:
            yield c, svc.telegram
    finally:
        app.dependency_overrides.clear()


def _upload(client, png, request_number="261209-001", report_type="completion_photo"):
    return client.post(
        "/api/v1/media/upload-report", headers=KEY,
        files={"file": ("p.png", png, "image/png")},
        data={"request_number": request_number, "report_type": report_type},
    )


def test_repeat_into_same_request_and_group_returns_same_record(client_and_telegram):
    client, telegram = client_and_telegram
    png = _png()
    first = _upload(client, png)
    second = _upload(client, png)

    assert first.status_code == 201 and second.status_code == 201, second.text
    assert second.json()["media_file"]["id"] == first.json()["media_file"]["id"]
    assert len(telegram.send_photo_calls) == 1  # повтор в канал не ушёл


@pytest.mark.parametrize("other", [
    {"request_number": "261209-002"},      # чужая заявка
    {"report_type": "before_photo"},       # та же заявка, другая группа
])
def test_same_file_elsewhere_is_rejected(client_and_telegram, other):
    client, telegram = client_and_telegram
    png = _png()
    assert _upload(client, png).status_code == 201

    resp = _upload(client, png, **other)

    assert resp.status_code == 409, resp.text
    assert resp.json()["message"] == "duplicate_photo"
    assert len(telegram.send_photo_calls) == 1


def test_concurrent_uploads_of_one_file_make_one_record(monkeypatch):
    """Оба прошли предпроверку (строки ещё нет) и отправили файл в канал;
    проигравший INSERT упирается в уникальный индекс и получает строку победителя."""
    from app.core.config import settings
    from app.services.media_storage import DuplicatePhotoError, MediaStorageService

    monkeypatch.setattr(settings, "photo_dedup_enabled", True)
    svc = MediaStorageService.__new__(MediaStorageService)
    svc.telegram = FakeTelegram()
    sha = uuid.uuid4().hex * 2
    persist = dict(
        category="completion_photo", description=None, tags=None, uploaded_by=1,
        filename="p.png", content_type="image/png", file_size=10, content_sha256=sha,
    )
    winner = svc._persist_upload_sync(make_fake_message(), "261209-003", **persist)
    loser = svc._persist_upload_sync(make_fake_message(), "261209-003", **persist)
    assert loser.id == winner.id

    with pytest.raises(DuplicatePhotoError):
        svc._persist_upload_sync(make_fake_message(), "261209-004", **persist)


def test_archived_record_does_not_block_reupload(client_and_telegram):
    from app.db.database import get_db_context
    from app.models.media import MediaFile

    client, _ = client_and_telegram
    png = _png()
    first_id = _upload(client, png).json()["media_file"]["id"]
    with get_db_context() as db:
        db.query(MediaFile).filter(MediaFile.id == first_id).update({"status": "archived"})

    resp = _upload(client, png, request_number="261209-005")

    assert resp.status_code == 201, resp.text
    assert resp.json()["media_file"]["id"] != first_id


def test_resident_photos_are_not_deduplicated(client_and_telegram):
    """Житель вправе приложить то же фото к повторной заявке."""
    client, _ = client_and_telegram
    png = _png()
    for number in ("261209-006", "261209-007"):
        resp = client.post(
            "/api/v1/media/upload", headers=KEY,
            files={"file": ("p.png", png, "image/png")},
            data={"request_number": number, "category": "request_photo"},
        )
        assert resp.status_code == 201, resp.text


def test_flag_off_keeps_old_behaviour(client_and_telegram, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "photo_dedup_enabled", False)
    client, _ = client_and_telegram
    png = _png()
    assert _upload(client, png).status_code == 201
    assert _upload(client, png, request_number="261209-008").status_code == 201
