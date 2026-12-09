"""SEC-021 — input validation on POST /api/v2/media/upload.

Pre-fix the endpoint forwarded `request_number` and `category` straight to
the downstream Media Service. An authenticated attacker could push values
like `../../etc/passwd` or arbitrary category strings to be interpreted by
the Media Service's storage layer (path-traversal / IDOR / log poisoning).

We validate at the proxy boundary:
  * `request_number` must match REQUEST_NUMBER_PATTERN (`YYMMDD-NNN`)
  * `category` must be a FileCategories enum value

Both fail with HTTP 422 *before* any outbound httpx call — verified here by
not mocking the Media Service.
"""
import io
import pytest


def _file_part(name: str = "evidence.jpg", content: bytes = b"\xff\xd8\xff\xe0test"):
    """A small in-memory file part suitable for multipart/form-data POSTs."""
    return ("file", (name, io.BytesIO(content), "image/jpeg"))


async def _seed_plain_request(db_session, request_number: str) -> None:
    """Гейт доступа здесь НАСТОЯЩИЙ (A9-P2-1: заглушка `_noop` делала тесты
    неспособными упасть). Клиент — менеджер из conftest; ему достаточно, чтобы
    заявка существовала."""
    from uk_management_bot.database.models.request import Request as RequestModel

    db_session.add(RequestModel(
        request_number=request_number, user_id=999999, category="Сантехника",
        urgency="Срочная", description="t", address="ул. Тестовая, 1",
        status="Новая", source="bot", media_files=[],
    ))
    await db_session.commit()


@pytest.mark.asyncio
async def test_invalid_request_number_rejected_before_media_service_call(client):
    """Path-traversal request_number is rejected at the proxy boundary."""
    resp = await client.post(
        "/api/v2/media/upload",
        files=[_file_part()],
        data={"request_number": "../../etc/passwd", "category": "request_photo"},
    )
    assert resp.status_code == 422, resp.text


@pytest.mark.asyncio
async def test_short_request_number_rejected(client):
    """Loose `\\d{3,}`-shaped numbers still get caught by `\\d{6}-\\d{3}`."""
    resp = await client.post(
        "/api/v2/media/upload",
        files=[_file_part()],
        data={"request_number": "1234-5", "category": "request_photo"},
    )
    assert resp.status_code == 422, resp.text


@pytest.mark.asyncio
async def test_before_photo_via_generic_upload_still_gated_by_request_access(client):
    """Категория «до» в whitelist с PR 0.2 (менеджер грузит за мастера, Р26), но
    гейты прежние: несуществующая заявка — 404 до вызова media-service. Мастеру
    через прокси по-прежнему нельзя (лимит и идемпотентность — у
    /requests/{n}/before-photo): `test_media_upload_hardening.py`."""
    resp = await client.post(
        "/api/v2/media/upload",
        files=[_file_part()],
        data={"request_number": "260524-001", "category": "before_photo"},
    )
    assert resp.status_code == 404, resp.text


@pytest.mark.asyncio
async def test_invalid_category_rejected(client):
    """`category` not in FileCategories enum → 422 via FastAPI validation."""
    resp = await client.post(
        "/api/v2/media/upload",
        files=[_file_part()],
        data={"request_number": "260524-001", "category": "../etc/passwd"},
    )
    assert resp.status_code == 422, resp.text


@pytest.mark.asyncio
async def test_well_formed_request_passes_validation_layer(client, db_session, monkeypatch):
    """Valid request_number + category get past validation. We stub the
    outbound httpx call so the test doesn't actually need the Media Service —
    the assertion is that we move past validation and produce a normal proxy
    response shape."""
    from uk_management_bot.api import main as api_main

    class _StubResp:
        status_code = 200
        text = "ok"

        @staticmethod
        def json():
            return {"id": "media-stub", "ok": True}

    class _StubClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, headers=None, files=None, data=None):
            # Capture the forwarded payload so the test asserts what the
            # proxy actually relays.
            _StubClient.last_url = url
            _StubClient.last_data = data
            return _StubResp()

    monkeypatch.setattr(api_main.httpx, "AsyncClient", _StubClient)
    # MEDIA_SERVICE_URL must be set for the proxy to not 503.
    monkeypatch.setattr(api_main.settings, "MEDIA_SERVICE_URL", "http://stub-media")
    await _seed_plain_request(db_session, "260524-001")

    resp = await client.post(
        "/api/v2/media/upload",
        files=[_file_part()],
        data={"request_number": "260524-001", "category": "completion_photo"},
    )

    assert resp.status_code == 200, resp.text
    assert resp.json() == {"id": "media-stub", "ok": True}
    assert _StubClient.last_url.endswith("/api/v1/media/upload")
    # Enum-valued category is forwarded as its string value, not the enum repr.
    assert _StubClient.last_data["category"] == "completion_photo"
    assert _StubClient.last_data["request_number"] == "260524-001"


@pytest.mark.asyncio
async def test_spoofed_content_rejected_by_magic_bytes(client, db_session, monkeypatch):
    """H2: bytes that aren't a real media file are rejected even with a valid
    image Content-Type header, BEFORE any outbound media-service call."""
    from uk_management_bot.api import main as api_main

    called = {"n": 0}

    class _StubClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, *a, **k):
            called["n"] += 1
            raise AssertionError("media service must not be called for spoofed content")

    monkeypatch.setattr(api_main.httpx, "AsyncClient", _StubClient)
    monkeypatch.setattr(api_main.settings, "MEDIA_SERVICE_URL", "http://stub-media")
    await _seed_plain_request(db_session, "260524-001")

    resp = await client.post(
        "/api/v2/media/upload",
        files=[("file", ("x.jpg", io.BytesIO(b"<html><script>alert(1)</script>"), "image/jpeg"))],
        data={"request_number": "260524-001", "category": "completion_photo"},
    )
    assert resp.status_code == 422, resp.text
    assert called["n"] == 0


@pytest.mark.asyncio
async def test_forwarded_content_type_is_sniffed_not_client(client, db_session, monkeypatch):
    """H2: the proxy forwards a server-derived content_type (from magic bytes),
    not the client-supplied header — a client lying image/png over JPEG bytes
    is relayed as image/jpeg."""
    from uk_management_bot.api import main as api_main

    captured = {}

    class _StubResp:
        status_code = 200
        text = "ok"

        @staticmethod
        def json():
            return {"ok": True}

    class _StubClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, headers=None, files=None, data=None):
            captured["files"] = files
            return _StubResp()

    monkeypatch.setattr(api_main.httpx, "AsyncClient", _StubClient)
    monkeypatch.setattr(api_main.settings, "MEDIA_SERVICE_URL", "http://stub-media")
    await _seed_plain_request(db_session, "260524-001")

    resp = await client.post(
        "/api/v2/media/upload",
        files=[("file", ("x.png", io.BytesIO(b"\xff\xd8\xff\xe0jpegdata"), "image/png"))],
        data={"request_number": "260524-001", "category": "request_photo"},
    )
    assert resp.status_code == 200, resp.text
    # files["file"] == (filename, bytes, content_type)
    assert captured["files"]["file"][2] == "image/jpeg"


# ── Маркер медиа-сервиса в Request.media_files ──────────────────────────
#
# Бот показывает исполнителю фото заявки из колонки media_files (telegram
# file_id). Загрузка через дашборд/TWA идёт мимо бота, поэтому прокси
# дописывает в колонку ссылку на медиа-сервис {"media_id", "type"}, а бот
# по ней скачивает байты (services/request_media_entries.py).

RN = "260911-601"


def _stub_media_service(monkeypatch, media_id=42):
    from uk_management_bot.api import main as api_main

    # Реальная форма ответа медиа-сервиса — MediaUploadResponse
    # (media_service/app/schemas/media.py): конверт с вложенным media_file,
    # а не плоский {"id"}. Плоский стаб здесь уже один раз спрятал дефект.
    upload_payload = {
        "media_file": {"id": media_id, "file_type": "photo", "category": "request_photo"},
        "file_url": f"/api/v1/media/{media_id}/file",
        "message": "Файл успешно загружен",
    }

    class _StubResp:
        status_code = 200
        text = "ok"

        @staticmethod
        def json():
            return upload_payload

    class _StubClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, headers=None, files=None, data=None):
            return _StubResp()

    monkeypatch.setattr(api_main.httpx, "AsyncClient", _StubClient)
    monkeypatch.setattr(api_main.settings, "MEDIA_SERVICE_URL", "http://stub-media")
    return upload_payload


async def _seed_request(db_session, media_files=None):
    from uk_management_bot.database.models.request import Request as RequestModel

    req = RequestModel(
        request_number=RN, user_id=999999, category="Сантехника", urgency="Срочная",
        description="t", address="ул. Тестовая, 1", apartment_id=None,
        status="Новая", source="bot", media_files=media_files or [],
    )
    db_session.add(req)
    await db_session.commit()
    return req


async def _media_files(db_session):
    from sqlalchemy import select
    from uk_management_bot.database.models.request import Request as RequestModel

    row = (await db_session.execute(
        select(RequestModel).where(RequestModel.request_number == RN)
        .execution_options(populate_existing=True)
    )).scalar_one()
    return row.media_files


async def _upload(client, category: str):
    return await client.post(
        "/api/v2/media/upload",
        files=[_file_part()],
        data={"request_number": RN, "category": category},
    )


@pytest.mark.asyncio
async def test_request_photo_upload_appends_media_marker(client, db_session, monkeypatch):
    _stub_media_service(monkeypatch, media_id=42)
    await _seed_request(db_session, media_files=["AgAC-legacy"])

    resp = await _upload(client, "request_photo")

    assert resp.status_code == 200, resp.text
    assert await _media_files(db_session) == ["AgAC-legacy", {"media_id": 42, "type": "photo"}]


@pytest.mark.asyncio
async def test_request_document_upload_marker_type_document(client, db_session, monkeypatch):
    _stub_media_service(monkeypatch, media_id=7)
    await _seed_request(db_session)

    resp = await _upload(client, "request_document")

    assert resp.status_code == 200, resp.text
    assert await _media_files(db_session) == [{"media_id": 7, "type": "document"}]


@pytest.mark.asyncio
async def test_duplicate_media_marker_not_appended(client, db_session, monkeypatch):
    _stub_media_service(monkeypatch, media_id=42)
    await _seed_request(db_session, media_files=[{"media_id": 42, "type": "photo"}])

    resp = await _upload(client, "request_photo")

    assert resp.status_code == 200, resp.text
    assert await _media_files(db_session) == [{"media_id": 42, "type": "photo"}]


@pytest.mark.asyncio
async def test_completion_upload_leaves_media_files_untouched(client, db_session, monkeypatch):
    _stub_media_service(monkeypatch, media_id=42)
    await _seed_request(db_session, media_files=["AgAC-legacy"])

    resp = await _upload(client, "completion_photo")

    assert resp.status_code == 200, resp.text
    assert await _media_files(db_session) == ["AgAC-legacy"]


@pytest.mark.asyncio
async def test_upload_to_missing_request_is_404_before_media_service(client, monkeypatch):
    """Настоящий гейт: заявки нет — 404 ещё до похода в media-service.
    Ветка «строка исчезла между гейтом и маркером» проверяется напрямую в
    test_media_upload_hardening::test_append_marker_missing_row_is_noop."""
    _stub_media_service(monkeypatch, media_id=42)

    resp = await _upload(client, "request_photo")

    assert resp.status_code == 404, resp.text


@pytest.mark.asyncio
async def test_marker_appended_to_legacy_json_string_column(client, db_session, monkeypatch):
    """Legacy-строки: колонка хранит JSON-строку списка file_id."""
    _stub_media_service(monkeypatch, media_id=42)
    await _seed_request(db_session, media_files='["AgAC-legacy"]')

    resp = await _upload(client, "request_photo")

    assert resp.status_code == 200, resp.text
    assert await _media_files(db_session) == ["AgAC-legacy", {"media_id": 42, "type": "photo"}]


@pytest.mark.asyncio
async def test_marker_does_not_explode_non_list_legacy_value(client, db_session, monkeypatch):
    """JSON-строка, декодирующаяся в строку: `[*current]` разложил бы file_id
    посимвольно — значение оборачивается элементом, не теряется."""
    _stub_media_service(monkeypatch, media_id=42)
    await _seed_request(db_session, media_files='"AgAC-legacy"')

    resp = await _upload(client, "request_photo")

    assert resp.status_code == 200, resp.text
    assert await _media_files(db_session) == ["AgAC-legacy", {"media_id": 42, "type": "photo"}]
