"""Похожие фото работ в разных заявках (5.2, И7): dHash после загрузки, пары — только сигнал.

- пересжатая копия в другой заявке → пара (SHA-256 её не ловит, загрузка не отклонена);
- «до» и «после» одной заявки, разные снимки и выключенный флаг → пар нет.
"""
import io
import random
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from access_test_utils import FakeTelegram

KEY = {"X-API-Key": "testkey"}


def _jpeg(seed: int, quality: int = 90) -> bytes:
    """Случайная «картинка» 8×8 клеток, растянутая до 256 px: у разных seed — разный dHash."""
    rnd = random.Random(seed)
    small = Image.new("L", (8, 8))
    small.putdata([rnd.randrange(256) for _ in range(64)])
    out = io.BytesIO()
    small.resize((256, 256), Image.BILINEAR).convert("RGB").save(out, "JPEG", quality=quality)
    return out.getvalue()


@pytest.fixture
def client(monkeypatch):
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
            yield c
    finally:
        app.dependency_overrides.clear()


def _upload(client, data, request_number, report_type="completion_photo"):
    resp = client.post("/api/v1/media/upload-report", headers=KEY,
                       files={"file": ("p.jpg", data, "image/jpeg")},
                       data={"request_number": request_number, "report_type": report_type})
    assert resp.status_code == 201, resp.text
    return resp.json()["media_file"]["id"]


def _pairs(client) -> dict:
    now = datetime.now(timezone.utc)
    resp = client.get("/api/v1/media/similar-photos", headers=KEY, params={
        "date_from": (now - timedelta(hours=1)).isoformat(), "date_to": (now + timedelta(hours=1)).isoformat()})
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_recompressed_copy_in_other_request_is_a_pair(client):
    # seed 3: копия q60 даёт расстояние 0; снимок seed 103 — ~34 бита (подобрано, детерминировано)
    a = _upload(client, _jpeg(3), "SIM-A")
    b = _upload(client, _jpeg(3, quality=60), "SIM-B")             # другие байты, та же картинка
    _upload(client, _jpeg(3, quality=75), "SIM-A", "before_photo")  # та же заявка — не сигнал
    c = _upload(client, _jpeg(103), "SIM-C")                         # другой снимок
    body = _pairs(client)
    assert body["enabled"] is True
    ids = [{p["a"]["id"], p["b"]["id"]} for p in body["pairs"]]
    assert {a, b} in ids
    assert all(c not in pair for pair in ids)
    assert all(p["a"]["request_number"] != p["b"]["request_number"] for p in body["pairs"])


def test_phash_off_with_flag_and_for_non_images(monkeypatch):
    from app.core.config import settings
    from app.services.similar_photos import phash

    monkeypatch.setattr(settings, "photo_dedup_enabled", True)
    assert phash("completion_photo", "image/jpeg", b"not an image") is None
    assert phash("request_photo", "image/jpeg", _jpeg(1)) is None          # фото жителя — не фото работ
    assert phash("completion_photo", "image/jpeg", _jpeg(1)) is not None
    monkeypatch.setattr(settings, "photo_dedup_enabled", False)
    assert phash("completion_photo", "image/jpeg", _jpeg(1)) is None


def test_bad_period_is_422(client):
    now = datetime.now(timezone.utc).isoformat()
    assert client.get("/api/v1/media/similar-photos", headers=KEY,
                      params={"date_from": now, "date_to": now}).status_code == 422
