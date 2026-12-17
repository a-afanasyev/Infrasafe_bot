"""ACC-SEC-01 (а)/(б): фото списания и скан прихода — только свои загрузки учёта.

Аудит 2026-12-17 на стенде: правило «без фото — только с правом задним числом»
и «приход без накладной нельзя» обходились выдуманным ID медиа — прокси
проверял лишь непустой список. Теперь каждый ID сверяется с media-service:
файл есть и не удалён, загружен через учёт (`rc-…`) и этим же пользователем.
"""
import httpx
import pytest

from tests.api.test_accounting_proxy import TOKEN, _act_as, _service
from uk_management_bot import integrations
from uk_management_bot.config.settings import settings

pytestmark = pytest.mark.asyncio
UID = 710


@pytest.fixture
def live(monkeypatch):
    monkeypatch.setattr(settings, "ACCOUNTING_SERVICE_TOKEN", TOKEN)
    monkeypatch.setattr(settings, "ACCOUNTING_SERVICE_URL", "http://accounting-api.internal:8102/v1")


class Media:
    """media-service: id → метаданные (или None = 404, или исключение = недоступен)."""

    def __init__(self, rows=None, down=False):
        self.rows, self.down = rows or {}, down

    async def get_media_meta(self, media_id):
        if self.down:
            raise httpx.ConnectError("media down")
        return self.rows.get(media_id)


def _meta(uploaded_by=UID, number="rc-0123456789ab", status="active"):
    return {"uploaded_by_user_id": uploaded_by, "request_number": number, "status": status}


ISSUE = {"object_kind": "general", "reason": "замена ламп в холле", "lines": [{"material_id": 5, "qty": "2"}]}
RECEIPT = {"doc_date": "2026-12-17", "lines": [{"material_id": 5, "qty": "2", "amount": "100"}]}


async def _post(client, path, body):
    return await client.post(f"/api/v2/accounting{path}", json=body)


@pytest.mark.parametrize("path,body,field", [
    ("/issues/object", ISSUE, "photo_media_ids"),
    ("/receipts", RECEIPT, "attachment_media_ids"),
])
@pytest.mark.parametrize("rows", [
    {},                                              # выдуманный ID — в media-service нет
    {41: _meta(uploaded_by=999)},                    # чужая загрузка
    {41: _meta(number="250101-001")},                # не учёт: фото заявки / документ жителя
    {41: _meta(status="deleted")},                   # удалённый файл
])
async def test_foreign_or_fake_media_is_refused_before_the_service(client, live, db_session, monkeypatch,
                                                                   path, body, field, rows):
    monkeypatch.setattr(settings, "ACCOUNTING_MODE", "live")
    seen = _service(monkeypatch, lambda request: httpx.Response(200, json={"issues": [], "id": 1}))
    monkeypatch.setattr(integrations, "get_media_client", lambda: Media(rows))
    await _act_as(db_session, '["engineer"]', uid=UID)
    r = await _post(client, path, {**body, field: [41]})
    assert r.status_code == 422 and r.json()["detail"] == "attachment_not_found", r.text
    assert seen == [], "до сервиса учёта отказ не доходит"


@pytest.mark.parametrize("path,body,field", [
    ("/issues/object", ISSUE, "photo_media_ids"),
    ("/receipts", RECEIPT, "attachment_media_ids"),
])
async def test_own_accounting_upload_passes(client, live, db_session, monkeypatch, path, body, field):
    monkeypatch.setattr(settings, "ACCOUNTING_MODE", "live")
    seen = _service(monkeypatch, lambda request: httpx.Response(200, json={"issues": [], "id": 1}))
    monkeypatch.setattr(integrations, "get_media_client", lambda: Media({41: _meta(), 42: _meta()}))
    await _act_as(db_session, '["engineer"]', uid=UID)
    r = await _post(client, path, {**body, field: [41, 42]})
    assert r.status_code == 200, r.text
    assert len(seen) == 1


async def test_media_unavailable_is_503_not_a_pass(client, live, db_session, monkeypatch):
    monkeypatch.setattr(settings, "ACCOUNTING_MODE", "live")
    seen = _service(monkeypatch, lambda request: httpx.Response(200, json={"issues": []}))
    monkeypatch.setattr(integrations, "get_media_client", lambda: Media(down=True))
    await _act_as(db_session, '["engineer"]', uid=UID)
    r = await _post(client, "/issues/object", {**ISSUE, "photo_media_ids": [41]})
    assert r.status_code == 503 and r.json()["detail"] == "media_unavailable"
    assert seen == []
