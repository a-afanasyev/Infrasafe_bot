"""«Материалы v2», PR 1.4: прокси `/api/v2/accounting` с заглушкой сервиса.

Режим `off` — модуля снаружи нет (404); права — по действию каталога; отказы и
недоступность сервиса маппятся в понятные коды; исполнителю не уходит ни одного
денежного поля (R4).
"""
import inspect
import json
from datetime import timedelta
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException
from pydantic import BaseModel

import uk_management_bot.api.accounting.schemas as schemas
import uk_management_bot.integrations.accounting_client as client_module
from uk_management_bot.api.accounting import router as router_module
from uk_management_bot.api.dependencies import get_current_user
from uk_management_bot.api.main import app
from uk_management_bot.config.settings import settings
from uk_management_bot.database.models.user import User
from uk_management_bot.utils.business_time import business_today

pytestmark = pytest.mark.asyncio
URL = "/api/v2/accounting/status"
TOKEN = "t" * 32


@pytest.fixture
def live(monkeypatch):
    monkeypatch.setattr(settings, "ACCOUNTING_MODE", "prepare")
    monkeypatch.setattr(settings, "ACCOUNTING_SERVICE_TOKEN", TOKEN)
    monkeypatch.setattr(settings, "ACCOUNTING_SERVICE_URL", "http://accounting-api.internal:8102/v1")


def _service(monkeypatch, handler):
    """Подменить HTTP-транспорт клиента: до сервиса запросы не доходят."""
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    real = httpx.AsyncClient
    monkeypatch.setattr(client_module.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(record), **kw))
    return seen


def _own_media(monkeypatch, uid: int) -> None:
    """media-service: любой ID — своя загрузка учёта этого пользователя (ACC-SEC-01)."""
    from uk_management_bot import integrations

    class Media:
        async def get_media_meta(self, media_id):
            return {"uploaded_by_user_id": uid, "request_number": "rc-0123456789ab", "status": "active"}

    monkeypatch.setattr(integrations, "get_media_client", lambda: Media())


async def _act_as(db_session, roles: str, uid: int = 700) -> None:
    user = User(id=uid, telegram_id=90000 + uid, first_name="Анна", last_name="Ким",
                roles=roles, active_role="executor", status="approved")
    db_session.add(user)
    await db_session.commit()
    app.dependency_overrides[get_current_user] = lambda: user


async def test_mode_off_hides_the_module(client, monkeypatch):
    monkeypatch.setattr(settings, "ACCOUNTING_MODE", "off")
    assert (await client.get(URL)).status_code == 404


async def test_status_passes_token_and_actor_snapshot(client, live, manager_user, monkeypatch):
    seen = _service(monkeypatch, lambda request: httpx.Response(200, json={"status": "ok"}))

    response = await client.get(URL)

    assert response.status_code == 200 and response.json() == {"mode": "prepare", "service": "ok", "ledger": False, "signers": {}}
    (request,) = seen
    assert str(request.url) == "http://accounting-api.internal:8102/v1/status"
    assert request.headers["X-Service-Token"] == TOKEN
    assert request.headers["X-Actor-Id"] == str(manager_user.id)
    assert request.headers["X-Actor-Name"].isascii()


@pytest.mark.parametrize("roles,expected", [('["executor"]', 403), ('["material_accountant"]', 200)])
async def test_panel_is_gated_by_catalog_action(client, live, db_session, monkeypatch, roles, expected):
    _service(monkeypatch, lambda request: httpx.Response(200, json={"status": "ok"}))
    await _act_as(db_session, roles)
    assert (await client.get(URL)).status_code == expected


@pytest.mark.parametrize("handler", [
    lambda request: httpx.Response(500),
    lambda request: httpx.Response(200, text="not json"),
    lambda request: (_ for _ in ()).throw(httpx.ConnectError("boom")),
])
async def test_service_trouble_is_reported_not_raised(client, live, monkeypatch, handler):
    _service(monkeypatch, handler)
    response = await client.get(URL)
    assert response.status_code == 200 and response.json()["service"] == "unavailable"


async def test_missing_token_fails_closed_without_request(client, live, monkeypatch):
    monkeypatch.setattr(settings, "ACCOUNTING_SERVICE_TOKEN", "")
    seen = _service(monkeypatch, lambda request: httpx.Response(200, json={}))
    assert (await client.get(URL)).json()["service"] == "unavailable"
    assert seen == []


@pytest.mark.parametrize("status,body,detail", [
    (409, {"detail": "insufficient_stock"}, "insufficient_stock"),
    (422, {"detail": "bad_qty"}, "bad_qty"),
    (404, ["not", "a", "dict"], "accounting_refused"),
])
async def test_client_passes_service_refusals_through(live, monkeypatch, status, body, detail):
    _service(monkeypatch, lambda request: httpx.Response(status, json=body))
    with pytest.raises(HTTPException) as exc:
        await client_module.service_request("POST", "/issues/post", SimpleNamespace(
            id=5, first_name=None, last_name=None), json={})
    assert (exc.value.status_code, exc.value.detail) == (status, detail)


async def test_public_schemas_carry_no_money_fields():
    """R4: исполнителю не уходит ни одного денежного поля. Любая модель с
    суффиксом Public проверяется по именам полей — новая модель под гейтом сразу."""
    public = [model for name, model in inspect.getmembers(schemas, inspect.isclass)
              if issubclass(model, BaseModel) and name.endswith("Public")]
    assert public, "нет ни одной Public-схемы"
    offenders = [f"{model.__name__}.{field}" for model in public for field in model.model_fields
                 if any(marker in field.lower() for marker in schemas.MONEY_FIELD_MARKERS)]
    assert offenders == []
    # Лишние поля сервиса схема отрезает, а не пропускает.
    item = schemas.MaterialPublic.model_validate({
        "id": 1, "name": "Кабель", "unit": "м", "is_integer": False, "free_qty": "12.5",
        "unit_price": "100.00", "total_amount": "1250.00"})
    assert set(item.model_dump()) == {"id", "name", "unit", "is_integer", "free_qty"}


async def test_accounting_mode_is_validated(monkeypatch):
    from uk_management_bot.config.settings import Settings

    monkeypatch.setenv("ACCOUNTING_MODE", "LIVE")
    assert Settings().ACCOUNTING_MODE == "live"
    monkeypatch.setenv("ACCOUNTING_MODE", "on")
    with pytest.raises(ValueError, match="ACCOUNTING_MODE"):
        Settings()
    assert router_module.router.dependencies, "роутер обязан гейтиться режимом"


@pytest.mark.parametrize("method,path,body,service_path", [
    ("put", "/categories/7", {"name": "Сантехника"}, "/categories/7"),
    ("put", "/materials/7", {"name": "Кран", "category_id": 1, "unit": "шт"}, "/materials/7"),
    ("put", "/suppliers/7", {"name": "ООО Вода"}, "/suppliers/7"),
    ("put", "/units/7", {"name": "шт"}, "/units/7"),
    ("post", "/units", {"name": "компл"}, "/units"),
    ("post", "/receipts/7/reverse", {"reason": "ошибка в накладной"}, "/receipts/7/reverse"),
    ("post", "/issues/7/reverse", {"reason": "ошибка мастера"}, "/issues/7/reverse"),
    ("put", "/purchases/7", {"lines": [{"material_id": 1, "qty": "2", "source_kind": "stock_up"}]}, "/purchases/7"),
    ("post", "/purchases/7/submit", None, "/purchases/7/submit"),
    ("post", "/purchases/7/approve", None, "/purchases/7/approve"),
    ("post", "/purchases/7/return", {"reason": "дорого"}, "/purchases/7/return"),
    ("post", "/purchases/7/close", None, "/purchases/7/close"),
    ("put", "/posting-rules/7", {"debit": "2310", "credit": "1010"}, "/posting-rules/7"),
])
async def test_routes_with_ids_reach_the_service(client, live, db_session, monkeypatch, method, path, body,
                                                 service_path):
    """Регрессия QA 2026-12-10: общий `Path()` на нескольких маршрутах ломал имена id (422)."""
    monkeypatch.setattr(settings, "ACCOUNTING_MODE", "live")
    monkeypatch.setattr(settings, "ACCOUNTING_LEDGER_ENABLED", True)
    seen = _service(monkeypatch, lambda request: httpx.Response(200, json={"id": 7}))
    await _act_as(db_session, '["manager", "material_accountant", "engineer"]')
    response = await getattr(client, method)(f"/api/v2/accounting{path}", json=body)
    assert response.status_code == 200, response.text
    assert str(seen[0].url).endswith(service_path)


async def test_object_issue_rules_and_retry_key(client, live, db_session, monkeypatch):
    """Списание без заявки: повтор формы с тем же ключом — тот же posting_id и id строк."""
    monkeypatch.setattr(settings, "ACCOUNTING_MODE", "live")
    seen = _service(monkeypatch, lambda request: httpx.Response(200, json={"issues": []}))
    await _act_as(db_session, '["engineer"]')
    _own_media(monkeypatch, 700)
    body = {"object_kind": "general", "reason": "замена ламп в холле", "photo_media_ids": [3],
            "client_key": "00000000-0000-4000-8000-000000000001", "lines": [{"material_id": 5, "qty": "2"}]}
    for _ in range(2):
        assert (await client.post("/api/v2/accounting/issues/object", json=body)).status_code == 200
    first, second = (json.loads(request.content) for request in seen)
    assert first["posting_id"] == second["posting_id"] and first["lines"] == second["lines"]

    future = (business_today() + timedelta(days=1)).isoformat()
    r = await client.post("/api/v2/accounting/issues/object", json={**body, "op_date": future})
    assert r.status_code == 422 and r.json()["detail"] == "op_date_in_future"
    past = (business_today() - timedelta(days=3)).isoformat()
    r = await client.post("/api/v2/accounting/issues/object", json={**body, "op_date": past})
    assert r.status_code == 403 and r.json()["detail"] == "backdate_not_allowed"  # инженер без backdate
    assert len(seen) == 2


LEDGER = "/api/v2/accounting/ledger/journal?date_from=2026-12-01&date_to=2026-12-31&account=1010"


async def test_ledger_is_gated_by_flag_and_actions(client, live, db_session, monkeypatch):
    """4.1: без ACCOUNTING_LEDGER_ENABLED — 404; регистры читает reports.read, правила и пересборку — бухгалтер."""
    monkeypatch.setattr(settings, "ACCOUNTING_MODE", "live")
    seen = _service(monkeypatch, lambda request: httpx.Response(200, json={"entries": [], "has_more": False}))
    await _act_as(db_session, '["engineer"]')
    assert (await client.get(LEDGER)).status_code == 404
    monkeypatch.setattr(settings, "ACCOUNTING_LEDGER_ENABLED", True)
    assert (await client.get(LEDGER)).status_code == 200
    assert dict(seen[0].url.params) == {"date_from": "2026-12-01", "date_to": "2026-12-31", "offset": "0",
                                        "account": "1010"}
    assert (await client.get(LEDGER.replace("1010", "1010;x"))).status_code == 422
    assert (await client.post("/api/v2/accounting/ledger/rebuild", json={"month": "2026-12-01"})).status_code == 403
    assert (await client.put("/api/v2/accounting/posting-rules/1",
                             json={"debit": "2310", "credit": "1010"})).status_code == 403


EXPORT = {"month": "2026-11-01", "version": 2, "created_at": "2026-12-01T05:00:00Z", "created_by": "Бухгалтер",
          "closed_at": "2026-12-01T04:00:00Z",
          "entries": [{"id": 1, "op_date": "2026-11-30", "debit": "1010", "credit": "6010", "amount": "1200.00",
                       "source_type": "receipt", "source_id": 3, "reversal_of": None, "material": "=HYPERLINK(1)",
                       "supplier": "ООО Свет", "supplier_inn": "301234567", "request_number": None,
                       "building": None, "yard": None}],
          "receipts": [{"doc_id": 3, "doc_date": "2026-11-30", "doc_number": "СФ-1", "supplier": "ООО Свет",
                        "supplier_inn": "301234567", "amount": "-500.00", "reversal_of_doc_id": 2}]}


async def test_export_files_and_rights(client, live, db_session, monkeypatch):
    """4.3: файл закрытого месяца XLSX/JSON (выгрузка — право бухгалтера), реестр приходов — reports.read;
    текст с «=» в XLSX остаётся текстом."""
    import io
    import json

    from openpyxl import load_workbook

    monkeypatch.setattr(settings, "ACCOUNTING_MODE", "live")
    monkeypatch.setattr(settings, "ACCOUNTING_LEDGER_ENABLED", True)
    _service(monkeypatch, lambda request: httpx.Response(
        200, json=EXPORT if request.url.path.endswith("/exports") else EXPORT["receipts"]))
    await _act_as(db_session, '["engineer"]')
    assert (await client.post("/api/v2/accounting/exports", json={"month": "2026-11-01"})).status_code == 403
    period = "date_from=2026-11-01&date_to=2026-11-30"
    assert (await client.get(f"/api/v2/accounting/reports/receipts?{period}")).json()[0]["doc_number"] == "СФ-1"
    app.dependency_overrides.pop(get_current_user, None)
    await _act_as(db_session, '["material_accountant"]', uid=701)
    r = await client.post("/api/v2/accounting/exports", json={"month": "2026-11-01"})
    assert r.status_code == 200 and 'filename="uk-materials-2026-11-v2.xlsx"' in r.headers["content-disposition"]
    book = load_workbook(io.BytesIO(r.content))
    entry = book["Проводки"][3]
    assert entry[4].value == "=HYPERLINK(1)" and entry[4].data_type == "s" and float(entry[3].value) == 1200
    assert float(book["Приходы (ЭСФ)"][3][4].value) == -500
    r = await client.post("/api/v2/accounting/exports", json={"month": "2026-11-01", "format": "json"})
    assert json.loads(r.content)["format"] == "uk-materials-export/1"
    r = await client.get(f"/api/v2/accounting/reports/receipts?{period}&format=xlsx")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/vnd.openxml")


async def test_print_forms_data_and_signers(client, live, db_session, monkeypatch):
    """4.4: данные форм — со склада (кладовщик читает), подписанты — из настроек в /status; кривой JSON — отказ на старте."""
    import pytest

    from uk_management_bot.config.settings import _form_signers

    monkeypatch.setattr(settings, "ACCOUNTING_MODE", "live")
    monkeypatch.setattr(settings, "ACCOUNTING_FORM_SIGNERS", {"director": "Каримов А.", "commission": ["Иванов И."]})
    seen = _service(monkeypatch, lambda request: httpx.Response(200, json={"path": request.url.path,
                                                                          "query": str(request.url.query)}))
    await _act_as(db_session, '["storekeeper"]')
    assert (await client.get(URL)).json()["signers"]["commission"] == ["Иванов И."]
    assert (await client.get("/api/v2/accounting/forms/receipts/7")).json()["path"].endswith("/receipts/7")
    r = await client.get("/api/v2/accounting/forms/issues?date_from=2026-11-01&date_to=2026-11-30"
                         "&doc_type=request&doc_type=object")
    assert r.status_code == 200 and "doc_type=request&doc_type=object" in r.json()["query"]
    r = await client.get("/api/v2/accounting/forms/receipts?date_from=2026-11-01&date_to=2026-11-30")
    assert r.json()["path"].endswith("/reports/receipts")
    assert (await client.get("/api/v2/accounting/forms/issues?date_from=2026-11-01&date_to=2026-11-30"
                             "&doc_type=bogus")).status_code == 422
    assert seen
    app.dependency_overrides.pop(get_current_user, None)
    await _act_as(db_session, '["executor"]', uid=702)
    assert (await client.get("/api/v2/accounting/forms/receipts/7")).status_code == 403

    assert _form_signers("") == {}
    for bad in ('{"cfo": "X"}', '{"commission": "X"}', '[1]'):
        with pytest.raises(ValueError):
            _form_signers(bad)


async def test_reports_turnover_consumption_and_request_costs(client, live, db_session, monkeypatch):
    """4.6: G1/G2 — по accounting.reports.read (кладовщику нет); G3 — v2 складывается с историей v1,
    сервис недоступен — аналитика не падает."""
    from decimal import Decimal

    from uk_management_bot.services.request_analytics.material_costs import get_requests_material_costs

    monkeypatch.setattr(settings, "ACCOUNTING_MODE", "live")
    down = []
    seen = _service(monkeypatch, lambda request: httpx.Response(500) if down else httpx.Response(200, json=(
        {"261201-001": "30.00"} if request.url.path.endswith("/request-costs")
        else [{"path": request.url.path, "query": str(request.url.query)}])))
    period = "date_from=2026-11-01&date_to=2026-11-30"
    await _act_as(db_session, '["storekeeper"]')
    assert (await client.get(f"/api/v2/accounting/reports/turnover?{period}")).status_code == 403
    app.dependency_overrides.pop(get_current_user, None)
    await _act_as(db_session, '["director"]', uid=702)
    assert (await client.get(f"/api/v2/accounting/reports/turnover?{period}")).json()[0]["path"].endswith("/reports/turnover")
    r = await client.get(f"/api/v2/accounting/reports/consumption?{period}&group=executor")
    assert "group=executor" in r.json()[0]["query"]
    assert (await client.get(f"/api/v2/accounting/reports/consumption?{period}&group=price")).status_code == 422
    app.dependency_overrides.pop(get_current_user, None)

    assert await get_requests_material_costs(db_session, ["261201-001", "261201-002"]) == {"261201-001": Decimal("30.00")}
    assert seen[-1].headers["X-Actor-Id"] == "0"  # сервис принимает только цифры (сквозь — test_reports)
    down.append(True)
    assert await get_requests_material_costs(db_session, ["261201-001"]) == {}
    monkeypatch.setattr(settings, "ACCOUNTING_MODE", "prepare")
    assert await get_requests_material_costs(db_session, ["261201-001"]) == {}



async def test_reports_signals(client, live, db_session, db_session_factory, monkeypatch):
    """5.2: сигналы H2 — по accounting.reports.read; категории — из ядра, доли исполнителей — из сервиса."""
    monkeypatch.setattr(settings, "ACCOUNTING_MODE", "live")
    import uk_management_bot.api.accounting.router as accounting_router

    monkeypatch.setattr(accounting_router, "AsyncSessionLocal", db_session_factory)
    import uk_management_bot.integrations as integrations

    photos = {"pairs": [], "truncated": False}
    windows = []

    class Media:
        async def similar_photos(self, date_from, date_to):
            windows.append((date_from, date_to))
            if len(windows) > 1:
                raise RuntimeError("media down")
            return photos

    monkeypatch.setattr(integrations, "get_media_client", lambda: Media())
    executors = [{"executor": "Иванов", "amount": "75.00", "waste_amount": "30.00", "own_issues": 2,
                  "no_photo_issues": 1}]
    seen = _service(monkeypatch, lambda request: httpx.Response(200, json=executors))
    period = "date_from=2026-11-01&date_to=2026-11-30"
    await _act_as(db_session, '["storekeeper"]')
    assert (await client.get(f"/api/v2/accounting/reports/signals?{period}")).status_code == 403
    app.dependency_overrides.pop(get_current_user, None)
    await _act_as(db_session, '["manager"]', uid=703)
    r = await client.get(f"/api/v2/accounting/reports/signals?{period}")
    long = await client.get("/api/v2/accounting/reports/signals?date_from=2026-01-01&date_to=2026-11-30")
    down = await client.get(f"/api/v2/accounting/reports/signals?{period}")
    app.dependency_overrides.pop(get_current_user, None)
    assert long.status_code == 422
    assert r.status_code == 200, r.text
    assert r.json() == {"no_materials": [], "above_typical": [], "executors": executors, "similar_photos": photos}
    assert windows[0][0].startswith("2026-10-31T19:00") and windows[0][1].startswith("2026-11-30T19:00")  # Ташкент
    assert down.status_code == 200 and down.json()["similar_photos"] is None  # media недоступен — остальное есть
    assert seen[0].url.path.endswith("/reports/executor-signals")

async def test_low_stock_from_any_posting_goes_to_purchasers(client, live, db_session, db_session_factory, monkeypatch):
    """5.1: поле low_stock в ответе любого проведения — рассылка в фоне; адресаты — кто ведёт закупки."""
    import uk_management_bot.services.notification_service as notification_service
    from uk_management_bot.services.request_materials import low_stock

    monkeypatch.setattr(settings, "ACCOUNTING_MODE", "live")
    item = {"material_id": 5, "name": "Кабель <ВВГ>", "unit": "м", "qty": "40.000", "min_stock": "50.000"}
    _service(monkeypatch, lambda request: httpx.Response(200, json={"issues": [], "low_stock": [item]}))
    scheduled = []
    monkeypatch.setattr(low_stock, "schedule", scheduled.append)
    await _act_as(db_session, '["engineer"]', uid=710)
    _own_media(monkeypatch, 710)
    r = await client.post("/api/v2/accounting/issues/object", json={
        "object_kind": "general", "reason": "щиток", "photo_media_ids": [1],
        "lines": [{"material_id": 5, "qty": "1"}]})
    app.dependency_overrides.pop(get_current_user, None)
    assert r.status_code == 200, r.text
    assert scheduled == [[item]]

    sent = []

    class Bot:
        async def send_message(self, **kwargs):
            sent.append(kwargs)

    monkeypatch.setattr(notification_service, "_get_shared_bot", lambda: Bot())
    db_session.add_all([
        User(id=711, telegram_id=90711, first_name="Ин", roles='["executor", "engineer"]', active_role="engineer",
             status="approved"),
        User(id=712, telegram_id=90712, first_name="Мен", roles='["manager"]', active_role="manager", status="approved"),
        User(id=713, telegram_id=90713, first_name="Нов", roles='["engineer"]', active_role="engineer", status="pending"),
    ])
    await db_session.commit()
    assert await low_stock.notify(db_session_factory, [item]) == 2          # 710 и 711 — инженеры, одобрены
    assert sorted(m["chat_id"] for m in sent) == [90710, 90711]
    assert "Кабель &lt;ВВГ&gt; — 40.000 м (min 50.000)" in sent[0]["text"]


PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


@pytest.mark.parametrize("failure, status, detail", [
    (httpx.HTTPStatusError("dup", request=httpx.Request("POST", "http://m"),
                           response=httpx.Response(409, json={"detail": "duplicate_photo"})), 409, "duplicate_photo"),
    (httpx.ConnectError("down"), 503, "media_unavailable"),
])
async def test_attachment_media_refusal_is_not_reported_as_outage(client, live, db_session, monkeypatch,
                                                                  failure, status, detail):
    """Накладная теми же байтами, что фото работ: media-service отвечает 409 — это повтор, а не «недоступно»."""
    import uk_management_bot.integrations as integrations

    async def upload(**kw):
        raise failure

    monkeypatch.setattr(settings, "ACCOUNTING_MODE", "live")
    monkeypatch.setattr(integrations, "get_media_client", lambda: SimpleNamespace(upload_report_media=upload))
    await _act_as(db_session, '["storekeeper"]')
    r = await client.post("/api/v2/accounting/attachments", files={"file": ("n.png", PNG, "image/png")})
    app.dependency_overrides.pop(get_current_user, None)
    assert (r.status_code, r.json()["detail"]) == (status, detail)


async def test_material_photo_upload_binds_only_the_uploaded_file(client, live, db_session, monkeypatch):
    """media_id позиции ставит только загрузка: PUT карточки с чужим id его не передаёт в сервис."""
    import uk_management_bot.api.routes.media_proxy as media_proxy
    import uk_management_bot.integrations as integrations

    async def upload(**kw):
        assert kw["request_number"].startswith("mt-")
        return {"media_file": {"id": 55}}

    async def stream(media_id):
        from fastapi.responses import Response
        return Response(str(media_id).encode())

    monkeypatch.setattr(integrations, "get_media_client", lambda: SimpleNamespace(upload_report_media=upload))
    monkeypatch.setattr(media_proxy, "stream_media_file", stream)
    seen = _service(monkeypatch, lambda request: httpx.Response(200, json={"id": 7, "photo_media_id": 55}))
    await _act_as(db_session, '["material_accountant"]')
    uploaded = await client.post("/api/v2/accounting/materials/7/photo", files={"file": ("p.png", PNG, "image/png")})
    assert uploaded.status_code == 200, uploaded.text
    assert [(r.method, r.url.path) for r in seen][-1] == ("PUT", "/v1/materials/7/photo")
    assert json.loads(seen[-1].content) == {"media_id": 55}

    await client.put("/api/v2/accounting/materials/7", json={"name": "Кран", "category_id": 1, "unit": "шт",
                                                             "photo_media_id": 999})
    assert "photo_media_id" not in json.loads(seen[-1].content)
    assert (await client.get("/api/v2/accounting/materials/7/photo")).content == b"55"
    assert (await client.delete("/api/v2/accounting/materials/7/photo")).status_code == 200
    assert json.loads(seen[-1].content) == {"media_id": None}
    app.dependency_overrides.pop(get_current_user, None)


async def test_material_photo_storekeeper_uploads_executor_denied(client, live, db_session, monkeypatch):
    """Решение владельца 2026-12-15: фото позиции грузит и кладовщик (`accounting.materials.photo`),
    справочник ему по-прежнему закрыт; без фото — 404."""
    import uk_management_bot.integrations as integrations

    async def upload(**kw):
        return {"media_file": {"id": 56}}

    monkeypatch.setattr(integrations, "get_media_client", lambda: SimpleNamespace(upload_report_media=upload))
    seen = _service(monkeypatch, lambda request: httpx.Response(200, json={"id": 7, "photo_media_id": None}))
    await _act_as(db_session, '["storekeeper"]')
    assert (await client.get("/api/v2/accounting/materials/7/photo")).status_code == 404
    uploaded = await client.post("/api/v2/accounting/materials/7/photo", files={"file": ("p.png", PNG, "image/png")})
    assert uploaded.status_code == 200, uploaded.text
    assert json.loads(seen[-1].content) == {"media_id": 56}
    assert (await client.delete("/api/v2/accounting/materials/7/photo")).status_code == 200
    refused = await client.put("/api/v2/accounting/materials/7", json={"name": "Кран", "category_id": 1, "unit": "шт"})
    assert refused.status_code == 403  # справочник — не его
    app.dependency_overrides.pop(get_current_user, None)
    await _act_as(db_session, '["executor"]', uid=701)
    denied = await client.post("/api/v2/accounting/materials/7/photo", files={"file": ("p.png", PNG, "image/png")})
    assert denied.status_code == 403
    app.dependency_overrides.pop(get_current_user, None)


async def test_request_issues_validates_number(client, live, db_session, monkeypatch):
    seen = _service(monkeypatch, lambda request: httpx.Response(200, json=[]))
    await _act_as(db_session, '["storekeeper"]')
    bad = await client.get("/api/v2/accounting/requests/abc/issues")
    good = await client.get("/api/v2/accounting/requests/261028-004/issues")
    app.dependency_overrides.pop(get_current_user, None)
    assert (bad.status_code, good.status_code, len(seen)) == (422, 200, 1)


DELETE_ROUTES = [
    ("post", "/issues/7/delete", {"reason": "ошибка ввода"}, "/issues/7/delete"),
    ("post", "/receipts/7/delete", {"reason": "ошибка ввода"}, "/receipts/7/delete"),
    ("delete", "/materials/7", None, "/materials/7"),
    ("delete", "/categories/7", None, "/categories/7"),
    ("delete", "/suppliers/7", None, "/suppliers/7"),
]


async def _call(client, method, path, body):
    if method == "delete":
        return await client.delete(f"/api/v2/accounting{path}")
    return await client.post(f"/api/v2/accounting{path}", json=body)


@pytest.mark.parametrize("method,path,body,service_path", DELETE_ROUTES)
async def test_delete_is_superadmin_only_by_default(client, live, db_session, monkeypatch, method, path, body,
                                                    service_path):
    """Решение владельца 2026-12-12: удалять записи учёта по умолчанию может только суперадмин."""
    monkeypatch.setattr(settings, "ACCOUNTING_MODE", "live")
    seen = _service(monkeypatch, lambda request: httpx.Response(200, json={"deleted": True}))
    await _act_as(db_session, '["manager", "material_accountant", "engineer"]', uid=701)
    refused = await _call(client, method, path, body)
    assert refused.status_code == 403 and seen == []

    monkeypatch.setattr(settings, "ADMIN_USER_IDS", [90000 + 701])
    allowed = await _call(client, method, path, body)
    app.dependency_overrides.pop(get_current_user, None)
    assert allowed.status_code == 200, allowed.text
    assert seen[0].method == method.upper() and str(seen[0].url).endswith(service_path)


async def test_receipt_redate_material_accountant_and_superadmin(client, live, db_session, monkeypatch):
    """Решение владельца 2026-12-12: дату прихода переносят бухгалтер материалов и суперадмин."""
    monkeypatch.setattr(settings, "ACCOUNTING_MODE", "live")
    seen = _service(monkeypatch, lambda request: httpx.Response(200, json={"doc_id": 7, "doc_date": "2026-12-01"}))
    body = {"doc_date": "2026-12-01", "reason": "дата накладной"}
    await _act_as(db_session, '["manager", "engineer", "storekeeper"]', uid=702)
    refused = await client.post("/api/v2/accounting/receipts/7/redate", json=body)
    assert refused.status_code == 403 and seen == []
    await _act_as(db_session, '["material_accountant"]', uid=703)
    allowed = await client.post("/api/v2/accounting/receipts/7/redate", json=body)
    assert allowed.status_code == 200, allowed.text
    assert str(seen[0].url).endswith("/receipts/7/redate") and json.loads(seen[0].content) == body
    assert (await client.post("/api/v2/accounting/receipts/7/redate",
                              json={"doc_date": "2026-12-01", "reason": ""})).status_code == 422
    monkeypatch.setattr(settings, "ADMIN_USER_IDS", [90000 + 704])
    await _act_as(db_session, '["manager"]', uid=704)
    superadmin = await client.post("/api/v2/accounting/receipts/7/redate", json=body)
    app.dependency_overrides.pop(get_current_user, None)
    assert superadmin.status_code == 200, superadmin.text
