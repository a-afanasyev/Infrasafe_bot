"""«Материалы v2», PR 2.3: черновик мастера, протокол проведения, применение в раннере.

Сервис учёта заглушён: подменяется `service_request` в модулях ядра.
"""
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import select

import uk_management_bot.api.accounting.router as accounting_router
import uk_management_bot.api.requests.materials as materials_router
import uk_management_bot.services.request_materials.lines as lines_module
import uk_management_bot.services.request_materials.posting as posting_module
import uk_management_bot.services.request_materials.resolve as resolve_module
from uk_management_bot.api.dependencies import get_current_user
from uk_management_bot.api.main import app
from uk_management_bot.config.settings import settings
from uk_management_bot.database.models.request import Request
from uk_management_bot.database.models.request_comment import RequestComment
from uk_management_bot.database.models.request_material import MaterialPosting, RequestMaterialLine
from uk_management_bot.database.models.user import User
from uk_management_bot.services.workflow_runner import run_command_async
from uk_management_bot.utils import constants as C
from uk_management_bot.utils.business_time import business_date_of
from uk_management_bot.utils.request_workflow import Action, ActionCommand, PrincipalRef, WorkflowError

pytestmark = pytest.mark.asyncio
NUMBER, OTHER_NUMBER = "261210-070", "261210-071"
EXECUTOR_ID, OTHER_ID = 71, 72
CATALOG = [{"id": 5, "name": "Кабель", "unit": "м", "is_integer": False},
           {"id": 6, "name": "Лампа", "unit": "шт", "is_integer": True}]


class FakeService:
    """Сервис учёта: каталог, склад, проведение; запоминает вызовы."""

    def __init__(self):
        self.calls, self.posted, self.reversed, self.deleted = [], {}, [], set()
        self.refuse: dict | None = None
        self.down = False

    async def __call__(self, method, path, user, **kwargs):
        self.calls.append((method, path, kwargs.get("json")))
        if self.down:
            raise HTTPException(503, "accounting_unavailable")
        if path == "/materials":
            return CATALOG
        if path == "/stock":
            return [{"material_id": 5, "qty": "100.000", "amount": "100.00"}]
        if path == "/issues/post":
            if self.refuse:
                raise HTTPException(409, self.refuse)
            body = kwargs["json"]
            result = {"issues": [{"line_id": line["line_id"], "issue_id": 900 + i, "material_id": line["material_id"],
                                  "qty": line["qty"], "total_cost": "1.00"} for i, line in enumerate(body["lines"])]}
            self.posted[body["posting_id"]] = result
            return result
        if path.startswith("/issues/") and path.endswith("/reverse"):
            if int(path.split("/")[2]) in self.deleted:
                raise HTTPException(404, {"code": "not_found", "message": "списание не найдено"})
            self.reversed.append(int(path.split("/")[2]))
            return {"id": 1}
        if path.startswith("/issues/postings/"):
            key = path.rsplit("/", 1)[1]
            if key not in self.posted:
                raise HTTPException(404, {"code": "posting_not_found"})
            return self.posted[key]
        raise AssertionError(path)


@pytest_asyncio.fixture
async def world(db_session, db_session_factory, manager_user, monkeypatch):
    for uid in (EXECUTOR_ID, OTHER_ID):
        db_session.add(User(id=uid, telegram_id=81000 + uid, first_name=f"Мастер{uid}",
                            roles='["executor"]', active_role="executor", status="approved"))
    for number, executor in ((NUMBER, EXECUTOR_ID), (OTHER_NUMBER, OTHER_ID)):
        db_session.add(Request(request_number=number, user_id=manager_user.id, category="plumbing",
                               description="течёт", status=C.REQUEST_STATUS_IN_PROGRESS, urgency="low",
                               executor_id=executor, assignment_type="individual"))
    await db_session.commit()
    service = FakeService()
    for module in (lines_module, posting_module, resolve_module):
        monkeypatch.setattr(module, "service_request", service)
    for module in (materials_router, accounting_router):
        monkeypatch.setattr(module, "AsyncSessionLocal", db_session_factory)
    monkeypatch.setattr(settings, "ACCOUNTING_MODE", "live")
    monkeypatch.setattr(settings, "PHOTO_RULES_ENABLED", False)
    return service


async def _act_as(db_session, uid):
    user = await db_session.get(User, uid)
    app.dependency_overrides[get_current_user] = lambda: user
    return user


def _add(client, payload, number=NUMBER):
    return client.post(f"/api/v2/requests/{number}/materials", json=payload)


async def test_executor_drafts_lines_without_prices(client, world, db_session):
    await _act_as(db_session, EXECUTOR_ID)
    added = await _add(client, {"material_id": 5, "qty": "2.5"})
    assert added.status_code == 201, added.text
    assert added.json()["material_name"] == "Кабель" and added.json()["state"] == "draft"
    text = await _add(client, {"name": "Хомут из старых запасов", "qty": "3"})
    assert text.json()["material_id"] is None
    assert (await _add(client, {"material_id": 6, "qty": "1.5"})).json()["detail"] == "integer_qty_required"
    listed = (await client.get(f"/api/v2/requests/{NUMBER}/materials")).json()
    assert len(listed) == 2
    assert not any(marker in key for item in listed for key in item for marker in ("price", "cost", "amount"))
    removed = await client.delete(f"/api/v2/requests/{NUMBER}/materials/{text.json()['line_id']}")
    assert removed.status_code == 204


async def test_foreign_request_and_mode(client, world, db_session, monkeypatch):
    await _act_as(db_session, EXECUTOR_ID)
    assert (await _add(client, {"material_id": 5, "qty": "1"}, OTHER_NUMBER)).status_code == 404
    assert (await _add(client, {"material_id": 5, "qty": "1", "name": "x"})).status_code == 422
    monkeypatch.setattr(settings, "ACCOUNTING_MODE", "prepare")
    assert (await _add(client, {"material_id": 5, "qty": "1"})).json()["detail"] == "accounting_not_live"


async def test_foreign_applicant_cannot_read_materials(client, world, db_session, manager_user):
    await _act_as(db_session, EXECUTOR_ID)
    await _add(client, {"material_id": 5, "qty": "1"})
    db_session.add(User(id=73, telegram_id=81073, first_name="Житель", roles='["applicant"]',
                        active_role="applicant", status="approved"))
    await db_session.commit()
    await _act_as(db_session, 73)
    assert (await client.get(f"/api/v2/requests/{NUMBER}/materials")).status_code == 403
    assert (await client.get(f"/api/v2/requests/{NUMBER}/cost-bearer")).status_code == 403
    # житель своей заявки видит только итог — черновика мастера нет
    (await db_session.get(Request, NUMBER)).user_id = 73
    await db_session.commit()
    assert (await client.get(f"/api/v2/requests/{NUMBER}/materials")).json() == []
    await _act_as(db_session, EXECUTOR_ID)
    assert len((await client.get(f"/api/v2/requests/{NUMBER}/materials")).json()) == 1
    assert (await client.get(f"/api/v2/requests/{NUMBER}/cost-bearer")).status_code == 403
    app.dependency_overrides[get_current_user] = lambda: manager_user
    assert (await client.get(f"/api/v2/requests/{NUMBER}/cost-bearer")).json() == {"cost_bearer": "uk"}


async def test_foreign_executor_cannot_delete_line(client, world, db_session):
    await _act_as(db_session, EXECUTOR_ID)
    line_id = (await _add(client, {"material_id": 5, "qty": "1"})).json()["line_id"]
    await _act_as(db_session, OTHER_ID)
    assert (await client.delete(f"/api/v2/requests/{NUMBER}/materials/{line_id}")).status_code == 404
    # чужая строка под номером своей заявки — тоже 404
    assert (await client.delete(f"/api/v2/requests/{OTHER_NUMBER}/materials/{line_id}")).status_code == 404
    await _act_as(db_session, EXECUTOR_ID)
    assert (await client.delete(f"/api/v2/requests/{NUMBER}/materials/{line_id}")).status_code == 204


async def test_catalog_free_qty_subtracts_other_drafts(client, world, db_session):
    await _act_as(db_session, OTHER_ID)
    await _add(client, {"material_id": 5, "qty": "30"}, OTHER_NUMBER)
    await _act_as(db_session, EXECUTOR_ID)
    catalog = (await client.get("/api/v2/accounting/catalog", params={"request_number": NUMBER})).json()
    assert {item["id"]: item["free_qty"] for item in catalog} == {5: "70.000", 6: "0"}
    assert set(catalog[0]) == {"id", "name", "unit", "is_integer", "free_qty"}
    # заявку отменили с черновиком — остаток больше не держится
    other = await db_session.get(Request, OTHER_NUMBER)
    other.status = C.REQUEST_STATUS_CANCELLED
    await db_session.commit()
    catalog = (await client.get("/api/v2/accounting/catalog", params={"request_number": NUMBER})).json()
    assert {item["id"]: item["free_qty"] for item in catalog}[5] == "100.000"


async def test_need_lines_do_not_hold_stock_or_block_completion(client, world, db_session, db_session_factory):
    """3.1: потребность для «Закупа» — не расход: остаток не держит, не проводится."""
    await _act_as(db_session, OTHER_ID)
    need = await _add(client, {"material_id": 5, "qty": "30", "kind": "need"}, OTHER_NUMBER)
    assert need.status_code == 201 and need.json()["kind"] == "need"
    assert (await _add(client, {"material_id": 5, "qty": "1", "kind": "waste"}, OTHER_NUMBER)).status_code == 422
    await _act_as(db_session, EXECUTOR_ID)
    catalog = (await client.get("/api/v2/accounting/catalog", params={"request_number": NUMBER})).json()
    assert {item["id"]: item["free_qty"] for item in catalog}[5] == "100.000"
    await _add(client, {"material_id": 5, "qty": "3", "kind": "need"})
    await _complete(db_session_factory)  # без posting: в черновике только потребность
    async with db_session_factory() as db:
        assert (await db.get(Request, NUMBER)).status == C.REQUEST_STATUS_EXECUTED
    assert not [c for c in world.calls if c[1] == "/issues/post"]


async def _complete(db_session_factory, posting_id=None):
    payload = {"posting_id": posting_id} if posting_id else {}
    command = ActionCommand(command_id=f"t:{uuid.uuid4()}", action=Action.EXECUTOR_COMPLETE, payload=payload)
    principal = PrincipalRef(kind="user", user_id=EXECUTOR_ID, source="api")
    return await run_command_async(db_session_factory, NUMBER, principal, command)


async def test_posting_then_runner_applies_lines_and_comment(client, world, db_session, db_session_factory):
    await _act_as(db_session, EXECUTOR_ID)
    await _add(client, {"material_id": 5, "qty": "2"})
    await _add(client, {"name": "Хомут", "qty": "1"})
    actor = await db_session.get(User, EXECUTOR_ID)

    posting_id = await posting_module.post_for_completion(db_session_factory, NUMBER, actor)
    assert (await _add(client, {"material_id": 5, "qty": "1"})).json()["detail"] == "posting_in_progress"
    assert await posting_module.post_for_completion(db_session_factory, NUMBER, actor) == posting_id
    assert [c[1] for c in world.calls].count("/issues/post") == 1  # повтор не шлёт второй раз
    body = next(c[2] for c in world.calls if c[1] == "/issues/post")
    assert body["request_number"] == NUMBER and body["executor_name"] == f"Мастер{EXECUTOR_ID}"

    await _complete(db_session_factory, posting_id)
    async with db_session_factory() as db:
        states = {line.material_name: (line.state, line.issue_id)
                  for line in (await db.execute(select(RequestMaterialLine))).scalars()}
        assert states == {"Кабель": ("posted", 900), "Хомут": ("unresolved", None)}
        assert (await db.get(MaterialPosting, posting_id)).state == "applied"
        comment = (await db.execute(select(RequestComment).where(
            RequestComment.comment_type == "material"))).scalar_one()
        assert comment.comment_text == "Материалы: Кабель — 2 м"
        assert (await db.get(Request, NUMBER)).status == C.REQUEST_STATUS_EXECUTED
    # после списания плательщик зафиксирован в документах учёта
    manager = User(id=7000, telegram_id=97000, first_name="М", roles='["manager"]', active_role="manager",
                   status="approved")
    db_session.add(manager)
    await db_session.commit()
    app.dependency_overrides[get_current_user] = lambda: manager
    locked = await client.put(f"/api/v2/requests/{NUMBER}/cost-bearer", json={"cost_bearer": "resident"})
    assert locked.status_code == 409 and locked.json()["detail"] == "cost_bearer_locked"


async def test_completion_without_posting_is_refused_when_catalog_draft_exists(client, world, db_session,
                                                                              db_session_factory):
    await _act_as(db_session, EXECUTOR_ID)
    await _add(client, {"material_id": 5, "qty": "2"})
    with pytest.raises(WorkflowError, match="materials_not_posted"):
        await _complete(db_session_factory)
    async with db_session_factory() as db:
        assert (await db.get(Request, NUMBER)).status == C.REQUEST_STATUS_IN_PROGRESS


async def test_service_refusal_returns_lines_to_draft(client, world, db_session, db_session_factory):
    await _act_as(db_session, EXECUTOR_ID)
    await _add(client, {"material_id": 5, "qty": "2"})
    actor = await db_session.get(User, EXECUTOR_ID)
    world.refuse = {"code": "insufficient_stock", "message": "не хватает", "available": "1"}
    with pytest.raises(posting_module.PostingRefused) as refused:
        await posting_module.post_for_completion(db_session_factory, NUMBER, actor)
    assert refused.value.code == "insufficient_stock" and refused.value.detail["available"] == "1"
    async with db_session_factory() as db:
        assert (await db.execute(select(RequestMaterialLine.state))).scalar_one() == "draft"
        assert (await db.execute(select(MaterialPosting.state))).scalar_one() == "failed"


async def test_service_down_keeps_prepared_and_reconcile_settles_it(client, world, db_session, db_session_factory):
    await _act_as(db_session, EXECUTOR_ID)
    await _add(client, {"material_id": 5, "qty": "2"})
    actor = await db_session.get(User, EXECUTOR_ID)
    world.down = True
    with pytest.raises(posting_module.PostingRefused, match="accounting_unavailable"):
        await posting_module.post_for_completion(db_session_factory, NUMBER, actor)
    world.down = False
    later = datetime.now(timezone.utc) + timedelta(minutes=20)
    assert await posting_module.reconcile_stale(db_session_factory, now=later) == 1
    async with db_session_factory() as db:
        assert (await db.execute(select(MaterialPosting.state))).scalar_one() == "failed"
        assert (await db.execute(select(RequestMaterialLine.state))).scalar_one() == "draft"


async def test_cost_bearer_is_manager_only(client, world, db_session, manager_user):
    app.dependency_overrides[get_current_user] = lambda: manager_user
    ok = await client.put(f"/api/v2/requests/{NUMBER}/cost-bearer", json={"cost_bearer": "resident"})
    assert ok.status_code == 200 and ok.json() == {"cost_bearer": "resident"}
    await _act_as(db_session, EXECUTOR_ID)
    denied = await client.put(f"/api/v2/requests/{NUMBER}/cost-bearer", json={"cost_bearer": "uk"})
    assert denied.status_code == 403


async def test_fresh_send_is_not_touched_by_reconcile(client, world, db_session, db_session_factory):
    await _act_as(db_session, EXECUTOR_ID)
    await _add(client, {"material_id": 5, "qty": "2"})
    actor = await db_session.get(User, EXECUTOR_ID)
    world.down = True
    with pytest.raises(posting_module.PostingRefused):
        await posting_module.post_for_completion(db_session_factory, NUMBER, actor)
    world.down = False
    soon = datetime.now(timezone.utc) + timedelta(minutes=5)
    assert await posting_module.reconcile_stale(db_session_factory, now=soon) == 0


async def test_posted_but_never_completed_is_reversed(client, world, db_session, db_session_factory):
    await _act_as(db_session, EXECUTOR_ID)
    await _add(client, {"material_id": 5, "qty": "2"})
    actor = await db_session.get(User, EXECUTOR_ID)
    posting_id = await posting_module.post_for_completion(db_session_factory, NUMBER, actor)
    async with db_session_factory() as db:
        old_line_id = (await db.execute(select(RequestMaterialLine.line_id))).scalar_one()
    # переход не случился (менеджер вернул заявку) — через 30 мин списание сторнируется
    later = datetime.now(timezone.utc) + timedelta(minutes=40)
    assert await posting_module.reconcile_stale(db_session_factory, now=later) == 1
    assert world.reversed == [900]
    async with db_session_factory() as db:
        assert (await db.get(MaterialPosting, posting_id)).state == "reversed"
        line = (await db.execute(select(RequestMaterialLine))).scalar_one()
        assert (line.state, line.posting_id) == ("draft", None)
        # сервис держит source_line_id сторнированного списания: повтор — с новым id
        assert line.line_id != old_line_id
    # заявку снова можно закрыть: новый ключ, новое списание
    assert await posting_module.post_for_completion(db_session_factory, NUMBER, actor) not in (None, posting_id)


async def test_deleted_issue_does_not_stall_compensation(client, world, db_session, db_session_factory):
    """Списание удалил суперадмин до компенсации: 404 = компенсировать нечего, строки — в черновик."""
    await _act_as(db_session, EXECUTOR_ID)
    await _add(client, {"material_id": 5, "qty": "2"})
    actor = await db_session.get(User, EXECUTOR_ID)
    posting_id = await posting_module.post_for_completion(db_session_factory, NUMBER, actor)
    world.deleted.add(900)
    later = datetime.now(timezone.utc) + timedelta(minutes=40)
    assert await posting_module.reconcile_stale(db_session_factory, now=later) == 1
    async with db_session_factory() as db:
        assert (await db.get(MaterialPosting, posting_id)).state == "reversed"
        assert (await db.execute(select(RequestMaterialLine.state))).scalar_one() == "draft"


async def test_applied_posting_is_not_reversed(client, world, db_session, db_session_factory):
    await _act_as(db_session, EXECUTOR_ID)
    await _add(client, {"material_id": 5, "qty": "2"})
    actor = await db_session.get(User, EXECUTOR_ID)
    posting_id = await posting_module.post_for_completion(db_session_factory, NUMBER, actor)
    await _complete(db_session_factory, posting_id)
    later = datetime.now(timezone.utc) + timedelta(minutes=40)
    assert await posting_module.reconcile_stale(db_session_factory, now=later) == 0
    assert world.reversed == []


def test_public_detail_drops_everything_but_whitelist():
    exc = posting_module.PostingRefused("insufficient_stock", 409,
                                        {"code": "insufficient_stock", "available": "1", "amount": "999.00",
                                         "message": "цена 10"})
    assert exc.public_detail() == {"code": "insufficient_stock", "available": "1"}


async def test_manager_patch_to_executed_posts_and_applies(client, world, db_session, db_session_factory,
                                                           manager_user, monkeypatch):
    """Канбан: PATCH «Выполнена» — проведение до смены статуса (LegacyStatusIntent через preflight)."""
    import uk_management_bot.api.requests.router as req_router
    monkeypatch.setattr(req_router, "AsyncSessionLocal", db_session_factory)
    await _act_as(db_session, EXECUTOR_ID)
    await _add(client, {"material_id": 5, "qty": "2"})
    app.dependency_overrides[get_current_user] = lambda: manager_user
    r = await client.patch(f"/api/v2/requests/{NUMBER}", json={"status": C.REQUEST_STATUS_EXECUTED})
    assert r.status_code == 200, r.text
    async with db_session_factory() as db:
        assert (await db.execute(select(RequestMaterialLine.state))).scalar_one() == "posted"
        assert (await db.execute(select(MaterialPosting.state))).scalar_one() == "applied"


async def test_manager_patch_refused_by_service_keeps_status(client, world, db_session, db_session_factory,
                                                              manager_user, monkeypatch):
    import uk_management_bot.api.requests.router as req_router
    monkeypatch.setattr(req_router, "AsyncSessionLocal", db_session_factory)
    await _act_as(db_session, EXECUTOR_ID)
    await _add(client, {"material_id": 5, "qty": "2"})
    world.refuse = {"code": "insufficient_stock", "message": "цена 10 сум", "available": "1"}
    app.dependency_overrides[get_current_user] = lambda: manager_user
    r = await client.patch(f"/api/v2/requests/{NUMBER}", json={"status": C.REQUEST_STATUS_EXECUTED})
    assert r.status_code == 409 and r.json()["detail"] == {"code": "insufficient_stock", "available": "1"}
    async with db_session_factory() as db:
        assert (await db.get(Request, NUMBER)).status == C.REQUEST_STATUS_IN_PROGRESS


async def _unresolved_line(client, db_session, db_session_factory, name="Хомут", qty="4"):
    await _act_as(db_session, EXECUTOR_ID)
    line_id = (await _add(client, {"name": name, "qty": qty})).json()["line_id"]
    await _complete(db_session_factory)
    return line_id


async def test_unresolved_matched_to_material_is_posted_on_execution_date(
        client, world, db_session, db_session_factory, manager_user):
    line_id = await _unresolved_line(client, db_session, db_session_factory, "Кабель ВВГ", "3")
    app.dependency_overrides[get_current_user] = lambda: manager_user
    queue = (await client.get("/api/v2/accounting/unresolved")).json()
    assert [(row["line_id"], row["name"], row["request_number"]) for row in queue] == [(line_id, "Кабель ВВГ", NUMBER)]

    r = await client.post(f"/api/v2/accounting/unresolved/{line_id}", json={"outcome": "material", "material_id": 5})
    assert r.status_code == 200, r.text
    assert (r.json()["state"], r.json()["material_name"], r.json()["unit"]) == ("posted", "Кабель", "м")
    body = next(c[2] for c in world.calls if c[1] == "/issues/post")
    executed = (await db_session.get(Request, NUMBER)).executed_at
    assert body["op_date"] == business_date_of(executed).isoformat() and body["request_number"] == NUMBER
    assert body["posting_id"] == str(uuid.uuid5(resolve_module.RESOLVE_NS, line_id))  # повтор не спишет дважды
    async with db_session_factory() as db:
        trail = (await db.execute(select(RequestComment.comment_text).where(
            RequestComment.comment_text.like("Разбор материалов:%")))).scalar_one()
    assert trail == "Разбор материалов: «Кабель ВВГ» — 3 → Кабель — 3 м"
    again = await client.post(f"/api/v2/accounting/unresolved/{line_id}", json={"outcome": "old_stock"})
    assert again.status_code == 409 and again.json()["detail"] == "already_resolved"
    assert (await client.get("/api/v2/accounting/unresolved")).json() == []


async def test_unresolved_old_stock_closes_without_posting_and_resident_sees_it(
        client, world, db_session, db_session_factory, manager_user):
    line_id = await _unresolved_line(client, db_session, db_session_factory)
    app.dependency_overrides[get_current_user] = lambda: manager_user
    r = await client.post(f"/api/v2/accounting/unresolved/{line_id}", json={"outcome": "old_stock"})
    assert r.status_code == 200 and r.json()["state"] == "old_stock"
    assert not [c for c in world.calls if c[1] == "/issues/post"]
    resident = await db_session.get(User, manager_user.id)  # автор заявки в фикстуре — менеджер
    app.dependency_overrides[get_current_user] = lambda: resident
    states = [line["state"] for line in (await client.get(f"/api/v2/requests/{NUMBER}/materials")).json()]
    assert states == ["old_stock"]


async def test_unresolved_queue_guards(client, world, db_session, db_session_factory, manager_user):
    line_id = await _unresolved_line(client, db_session, db_session_factory, "Лампочка", "2")
    assert (await client.get("/api/v2/accounting/unresolved")).status_code == 403  # мастер
    app.dependency_overrides[get_current_user] = lambda: manager_user
    url = f"/api/v2/accounting/unresolved/{line_id}"
    half = await client.post(url, json={"outcome": "material", "material_id": 6, "qty": "1.5"})
    assert half.status_code == 422 and half.json()["detail"] == "integer_qty_required"
    missing = await client.post(url, json={"outcome": "material", "material_id": 99})
    assert missing.status_code == 404 and missing.json()["detail"] == "material_not_found"
    assert (await client.post(url, json={"outcome": "material"})).json()["detail"] == "material_required"
    world.refuse = {"code": "insufficient_stock", "message": "x"}
    refused = await client.post(url, json={"outcome": "material", "material_id": 5})
    assert refused.status_code == 409 and refused.json()["detail"] == "insufficient_stock"
    async with db_session_factory() as db:
        assert (await db.get(RequestMaterialLine, line_id)).state == "unresolved"
    unknown = await client.post(f"/api/v2/accounting/unresolved/{uuid.uuid4()}", json={"outcome": "rejected"})
    assert unknown.status_code == 404


async def test_unresolved_lost_response_is_adopted_not_orphaned(client, world, db_session, db_session_factory,
                                                                manager_user):
    """Сервис провёл, ответ потерялся: «из старых запасов» не закрывает строку мимо списания."""
    line_id = await _unresolved_line(client, db_session, db_session_factory)
    world.posted[resolve_module.posting_key(line_id)] = {
        "issues": [{"line_id": line_id, "issue_id": 77, "material_id": 5, "qty": "4.000", "total_cost": "9"}]}
    app.dependency_overrides[get_current_user] = lambda: manager_user
    r = await client.post(f"/api/v2/accounting/unresolved/{line_id}", json={"outcome": "old_stock"})
    assert r.status_code == 409 and r.json()["detail"] == "already_resolved"
    async with db_session_factory() as db:
        line = await db.get(RequestMaterialLine, line_id)
        assert (line.state, line.issue_id, line.material_id, line.material_name) == ("posted", 77, 5, "Кабель")


# --- обрезки (Р29) -----------------------------------------------------------

@pytest_asyncio.fixture
async def waste_world(world, monkeypatch):
    import uk_management_bot.services.request_materials.waste as waste_module
    uploads = []

    async def upload(request_number, executor_id, photo, mime, *, category, name_suffix):
        uploads.append((request_number, category))
        return 55

    monkeypatch.setattr(waste_module, "upload_executor_photo", upload)
    monkeypatch.setattr(waste_module, "validate_completion_photo", lambda photo: "image/jpeg")
    world.uploads = uploads
    return world


def _waste(client, key, number=NUMBER, material_id="5", qty="0.7"):
    return client.post(f"/api/v2/requests/{number}/materials/waste",
                       data={"material_id": material_id, "qty": qty, "idempotency_key": key},
                       files={"photo": ("w.jpg", b"\xff\xd8\xff fake", "image/jpeg")})


async def test_executor_records_waste_once_per_attempt(client, waste_world, db_session):
    await _act_as(db_session, EXECUTOR_ID)
    key = str(uuid.uuid4())
    first = await _waste(client, key)
    assert first.status_code == 201, first.text
    assert (first.json()["kind"], first.json()["state"]) == ("waste", "waste_pending")
    again = await _waste(client, key)
    assert again.json()["line_id"] == first.json()["line_id"]
    assert [(n[:3], c) for n, c in waste_world.uploads] == [("ws-", "materials_photo")]  # псевдономер; повтор — без второй загрузки
    assert not [c for c in waste_world.calls if c[1] == "/issues/post"]  # остаток не тронут
    assert (await _waste(client, str(uuid.uuid4()), OTHER_NUMBER)).status_code == 404
    assert (await _waste(client, "not-a-uuid")).json()["detail"] == "invalid_idempotency_key"
    half = await _waste(client, str(uuid.uuid4()), material_id="6", qty="0.5")
    assert half.json()["detail"] == "integer_qty_required"


async def test_waste_confirmed_posts_waste_operation_with_photo(client, waste_world, db_session, db_session_factory,
                                                                manager_user):
    await _act_as(db_session, EXECUTOR_ID)
    line_id = (await _waste(client, str(uuid.uuid4()))).json()["line_id"]
    assert (await client.get("/api/v2/accounting/waste")).status_code == 403  # мастер не решает
    app.dependency_overrides[get_current_user] = lambda: manager_user
    queue = (await client.get("/api/v2/accounting/waste")).json()
    assert [(row["line_id"], row["photo_media_id"]) for row in queue] == [(line_id, 55)]
    r = await client.post(f"/api/v2/accounting/waste/{line_id}", json={"decision": "confirm"})
    assert r.status_code == 200 and r.json()["state"] == "waste_posted", r.text
    body = next(c[2] for c in waste_world.calls if c[1] == "/issues/post")
    assert (body["doc_type"], body["photo_media_ids"], body["request_number"]) == ("waste", [55], NUMBER)
    again = await client.post(f"/api/v2/accounting/waste/{line_id}", json={"decision": "reject"})
    assert again.status_code == 409 and again.json()["detail"] == "already_resolved"
    async with db_session_factory() as db:
        trail = (await db.execute(select(RequestComment.comment_text).where(
            RequestComment.comment_text.like("Обрезок%")))).scalar_one()
    assert trail == "Обрезок «Кабель» — 0.7 м — списан в отходы (0.7)"
    locked = await client.put(f"/api/v2/requests/{NUMBER}/cost-bearer", json={"cost_bearer": "resident"})
    assert locked.status_code == 409 and locked.json()["detail"] == "cost_bearer_locked"


async def test_waste_rejected_and_lost_response_adopted(client, waste_world, db_session, db_session_factory,
                                                        manager_user):
    import uk_management_bot.services.request_materials.waste as waste_module
    await _act_as(db_session, EXECUTOR_ID)
    rejected_id = (await _waste(client, str(uuid.uuid4()))).json()["line_id"]
    lost_id = (await _waste(client, str(uuid.uuid4()), qty="1.2")).json()["line_id"]
    app.dependency_overrides[get_current_user] = lambda: manager_user
    r = await client.post(f"/api/v2/accounting/waste/{rejected_id}", json={"decision": "reject"})
    assert r.json()["state"] == "rejected"
    waste_world.posted[waste_module.posting_key(lost_id)] = {
        "issues": [{"line_id": lost_id, "issue_id": 31, "material_id": 5, "qty": "1.2", "total_cost": "3"}]}
    r = await client.post(f"/api/v2/accounting/waste/{lost_id}", json={"decision": "reject"})
    assert r.status_code == 409
    async with db_session_factory() as db:
        assert (await db.get(RequestMaterialLine, lost_id)).state == "waste_posted"
    assert (await client.get("/api/v2/accounting/waste")).json() == []


async def test_purchase_needs_and_supplier_csv(client, world, db_session, monkeypatch):
    """3.2: сводная потребность = дефицит сервиса + «нужно купить» заявок в «Закупе»; CSV без формул."""
    await _act_as(db_session, EXECUTOR_ID)
    await _add(client, {"material_id": 5, "qty": "10", "kind": "need"})
    await _add(client, {"name": "Хомут", "qty": "4", "kind": "need"})
    await _add(client, {"material_id": 5, "qty": "1"})  # расход — не потребность
    await _act_as(db_session, OTHER_ID)
    await _add(client, {"material_id": 5, "qty": "7", "kind": "need"}, OTHER_NUMBER)  # «В работе» — не в сводке
    (await db_session.get(Request, NUMBER)).status = C.REQUEST_STATUS_PURCHASE
    await db_session.commit()

    async def service(method, path, user, **kwargs):
        if path == "/purchases/deficit":
            return {"deficit": [{"material_id": 6}], "ordered_requests": [NUMBER]}
        assert path == "/purchases/3"
        return {"lines": [{"material_name": '=HYPERLINK("x")', "sku": "-1", "purchase_unit": "шт", "qty": "2"}]}

    monkeypatch.setattr(accounting_router, "service_request", service)
    await _act_as(db_session, EXECUTOR_ID)
    assert (await client.get("/api/v2/accounting/purchases/needs")).status_code == 403
    db_session.add(User(id=7100, telegram_id=97100, first_name="Инж", roles='["engineer"]',
                        active_role="engineer", status="approved"))
    await db_session.commit()
    await _act_as(db_session, 7100)
    needs = (await client.get("/api/v2/accounting/purchases/needs")).json()
    assert needs["deficit"] == [{"material_id": 6}]
    assert [(n["material_name"], n["qty"], n["ordered"]) for n in needs["requests"]] == [
        ("Кабель", "10.000", True), ("Хомут", "4.000", True)]
    csv_text = (await client.get("/api/v2/accounting/purchases/3/export.csv")).text
    assert csv_text.splitlines()[1] == """"'=HYPERLINK(""x"")";'-1;шт;2"""


async def test_inventory_post_sends_what_requests_hold(client, world, db_session, monkeypatch):
    """3.3, И14: «в заявках» для сличения считает ядро в момент проведения, клиент не подставит."""
    await _act_as(db_session, EXECUTOR_ID)
    await _add(client, {"material_id": 5, "qty": "2.5"})
    await _add(client, {"material_id": 5, "qty": "9", "kind": "need"})  # потребность — не на руках
    calls = []

    async def service(method, path, user, **kwargs):
        calls.append((path, kwargs.get("json")))
        return {"status": "posted", "lines": []}

    monkeypatch.setattr(accounting_router, "service_request", service)
    assert (await client.post("/api/v2/accounting/inventories/4/post", json={})).status_code == 403
    db_session.add(User(id=7200, telegram_id=97200, first_name="Кладовщик", roles='["storekeeper"]',
                        active_role="storekeeper", status="approved"))
    db_session.add(User(id=7201, telegram_id=97201, first_name="Бухгалтер", roles='["material_accountant"]',
                        active_role="material_accountant", status="approved"))
    await db_session.commit()
    await _act_as(db_session, 7200)
    denied = await client.post("/api/v2/accounting/inventories/4/post", json={})
    assert denied.status_code == 403  # кладовщик считает, проводит бухгалтер (design 4.1)
    await _act_as(db_session, 7201)
    r = await client.post("/api/v2/accounting/inventories/4/post", json={
        "in_requests": [{"material_id": 5, "qty": "0"}],
        "decisions": [{"material_id": 6, "decision": "ignore"}]})
    assert r.status_code == 200, r.text
    assert calls[-1] == ("/inventories/4/post", {
        "in_requests": [{"material_id": 5, "qty": "2.500"}],
        "decisions": [{"material_id": 6, "decision": "ignore", "price": None}]})
    abort = await client.post("/api/v2/accounting/inventories/4/abort", json={"reason": "зависла"})
    assert abort.status_code == 403  # снимает блокировку менеджер (Р54)


async def test_inventory_counts_pending_waste_once_and_waits_for_unresolved(client, waste_world, db_session, monkeypatch):
    """A15-11/A15-21: обрезок на проверке — «в заявках», списанное сервисом — уже нет;
    пока «Разбор» не пуст, инвентаризацию не начать и не провести."""
    from uk_management_bot.services.request_materials.lines import held_by_requests

    await _act_as(db_session, EXECUTOR_ID)
    assert (await _waste(client, str(uuid.uuid4()), qty="0.7")).status_code == 201
    await _add(client, {"material_id": 5, "qty": "3"})
    assert await held_by_requests(db_session) == {5: Decimal("3.700")}
    line = (await db_session.execute(select(RequestMaterialLine).where(RequestMaterialLine.kind == "used"))).scalar_one()
    posting = MaterialPosting(posting_id=str(uuid.uuid4()), request_number=NUMBER, state="prepared",
                              op_date=date(2026, 12, 10), lines=[], snapshot={}, lines_hash="x", actor_id=EXECUTOR_ID)
    db_session.add(posting)
    line.state, line.posting_id = "posting", posting.posting_id
    await db_session.commit()
    assert await held_by_requests(db_session) == {5: Decimal("3.700")}
    posting.state = "posted_external"  # сервис списал — в учётном остатке этого уже нет
    await db_session.commit()
    assert await held_by_requests(db_session) == {5: Decimal("0.700")}

    line.state, line.posting_id = "unresolved", None
    db_session.add(User(id=7300, telegram_id=97300, first_name="Бухгалтер", roles='["material_accountant"]',
                        active_role="material_accountant", status="approved"))
    await db_session.commit()
    await _act_as(db_session, 7300)
    for path in ("/inventories", "/inventories/4/post"):
        r = await client.post(f"/api/v2/accounting{path}", json={})
        assert (r.status_code, r.json()["detail"]) == (409, "unresolved_lines"), r.text


async def test_awaiting_stock_closes_after_unlock_with_press_time(client, world, db_session, db_session_factory,
                                                                  monkeypatch):
    """И5/И13: «Готово» при инвентаризации — «ждёт склад»; после снятия блокировки
    материалы проводятся датой нажатия, заявка «Выполнена» с временем нажатия."""
    import uk_management_bot.services.workflow_notifications as notifications
    from uk_management_bot.services import executor_completion
    from uk_management_bot.services.request_materials import awaiting

    async def no_notify(*args, **kwargs):
        return None

    monkeypatch.setattr(notifications, "dispatch_notify_intents_detached", no_notify)
    await _act_as(db_session, EXECUTOR_ID)
    await _add(client, {"material_id": 5, "qty": "2"})
    world.refuse = {"code": "warehouse_locked"}
    with pytest.raises(executor_completion.CompletionRefused, match="awaiting_stock"):
        await executor_completion._post_materials(db_session_factory, NUMBER, EXECUTOR_ID)
    pressed = datetime.now(timezone.utc) - timedelta(days=1)  # нажатие было вчера
    async with db_session_factory() as db:
        request = await db.get(Request, NUMBER)
        assert request.awaiting_stock_at is not None and request.status == C.REQUEST_STATUS_IN_PROGRESS
        assert request.awaiting_stock_by == EXECUTOR_ID
        request.awaiting_stock_at = pressed
        await db.commit()

    assert await awaiting.settle(db_session_factory) == 0  # склад ещё закрыт — ждём
    async with db_session_factory() as db:
        assert (await db.get(Request, NUMBER)).awaiting_stock_by == EXECUTOR_ID  # пометка возвращена
    world.refuse = None
    assert await awaiting.settle(db_session_factory) == 1
    async with db_session_factory() as db:
        request = await db.get(Request, NUMBER)
        assert request.status == C.REQUEST_STATUS_EXECUTED and request.awaiting_stock_at is None
        assert request.executed_at.replace(tzinfo=timezone.utc) == pressed
    body = [c[2] for c in world.calls if c[1] == "/issues/post"][-1]
    assert body["op_date"] == business_date_of(pressed).isoformat()


async def test_awaiting_stock_gives_up_on_shortage(client, world, db_session, db_session_factory):
    from uk_management_bot.services.request_materials import awaiting

    await _act_as(db_session, EXECUTOR_ID)
    await _add(client, {"material_id": 5, "qty": "2"})
    request = await db_session.get(Request, NUMBER)
    request.awaiting_stock_at, request.awaiting_stock_by = datetime.now(timezone.utc), EXECUTOR_ID
    await db_session.commit()
    world.refuse = {"code": "insufficient_stock", "material_id": 5, "available": "1"}
    assert await awaiting.settle(db_session_factory) == 0
    async with db_session_factory() as db:
        request = await db.get(Request, NUMBER)
        assert request.awaiting_stock_at is None and request.status == C.REQUEST_STATUS_IN_PROGRESS
        note = (await db.execute(select(RequestComment.comment_text).where(
            RequestComment.request_number == NUMBER))).scalar_one()
    assert note == "Заявка ждала склад, но не закрылась: insufficient_stock"


async def test_awaiting_stock_not_closed_by_reassigned_executor(client, world, db_session, db_session_factory):
    """Сек-ревью 3.3: заявку переназначили, пока склад был закрыт — новый исполнитель её не закрывает."""
    from uk_management_bot.services.request_materials import awaiting

    request = await db_session.get(Request, NUMBER)
    request.awaiting_stock_at, request.awaiting_stock_by = datetime.now(timezone.utc), EXECUTOR_ID + 1
    await db_session.commit()
    assert await awaiting.settle(db_session_factory) == 0
    async with db_session_factory() as db:
        request = await db.get(Request, NUMBER)
        assert request.status == C.REQUEST_STATUS_IN_PROGRESS and request.awaiting_stock_at is None
    assert not [c for c in world.calls if c[1] == "/issues/post"]


async def test_awaiting_stock_unexpected_error_keeps_mark(world, db_session, db_session_factory, monkeypatch):
    """Ревью 3.4: сбой доведения (не отказ сервиса) — пометка возвращается, цикл не падает."""
    from uk_management_bot.services.request_materials import awaiting
    from uk_management_bot.services.request_materials import posting as materials_posting

    async def boom(*args, **kwargs):
        raise RuntimeError("db down")

    monkeypatch.setattr(materials_posting, "post_for_completion", boom)
    request = await db_session.get(Request, NUMBER)
    request.awaiting_stock_at, request.awaiting_stock_by = datetime.now(timezone.utc), EXECUTOR_ID
    await db_session.commit()
    assert await awaiting.settle(db_session_factory) == 0
    async with db_session_factory() as db:
        assert (await db.get(Request, NUMBER)).awaiting_stock_by == EXECUTOR_ID


async def test_receipt_by_purchase_tells_executor_materials_arrived(client, world, db_session, monkeypatch):
    """D5: приход по закупке — мастеру незакрытой заявки, чья потребность в закупке; остальным — нет."""
    import uk_management_bot.services.notification_service as notification_service

    sent = []

    class Bot:
        async def send_message(self, **kwargs):
            sent.append(kwargs)

    purchase = {"id": 9, "lines": [
        {"material_id": 5, "material_name": "Кабель <ВВГ>", "source_kind": "request", "source_ref": NUMBER},
        {"material_id": 6, "material_name": "Лампа", "source_kind": "request", "source_ref": NUMBER},
        {"material_id": 5, "material_name": "Кабель", "source_kind": "request", "source_ref": OTHER_NUMBER},
        {"material_id": 5, "material_name": "Кабель", "source_kind": "stock_up", "source_ref": None}]}

    async def service(method, path, user, **kwargs):
        return purchase if method == "GET" else {"id": 1, "purchase_id": 9}

    monkeypatch.setattr(accounting_router, "service_request", service)
    monkeypatch.setattr(notification_service, "_get_shared_bot", lambda: Bot())
    (await db_session.get(Request, OTHER_NUMBER)).status = C.REQUEST_STATUS_CANCELLED  # закрытой — не шлём
    db_session.add(User(id=7202, telegram_id=97202, first_name="Кладовщик", roles='["storekeeper"]',
                        active_role="storekeeper", status="approved"))
    await db_session.commit()
    request = await db_session.get(Request, NUMBER)
    request.status = C.REQUEST_STATUS_PURCHASE
    await db_session.commit()
    await _act_as(db_session, EXECUTOR_ID)
    assert (await _add(client, {"material_id": 5, "qty": "10", "kind": "need"})).status_code == 201
    await _act_as(db_session, 7202)
    from tests.api.test_accounting_proxy import _own_media

    _own_media(monkeypatch, 7202)  # ACC-SEC-01: скан накладной — своя загрузка учёта
    r = await client.post("/api/v2/accounting/receipts", json={
        "purchase_id": 9, "doc_date": "2026-12-10", "attachment_media_ids": [1],
        "lines": [{"material_id": 5, "qty": "10", "amount": "100"}]})
    assert r.status_code == 200, r.text
    assert [(m["chat_id"], m["text"]) for m in sent] == [  # пришёл кабель, лампы ещё нет
        (81000 + EXECUTOR_ID, f"📦 По заявке <b>{NUMBER}</b> материалы поступили на склад: Кабель &lt;ВВГ&gt;")]
    sent.clear()  # номер заявки без её потребности (source_ref пишет клиент) — не шлём
    purchase["lines"] = [{"material_id": 6, "material_name": "Лампа", "source_kind": "request", "source_ref": NUMBER}]
    r = await client.post("/api/v2/accounting/receipts", json={
        "purchase_id": 9, "doc_date": "2026-12-10", "attachment_media_ids": [1],
        "lines": [{"material_id": 6, "qty": "1", "amount": "1"}]})
    assert r.status_code == 200 and sent == []


async def test_period_close_checks_core_blockers_first(client, world, db_session, monkeypatch):
    """4.2, И13: «ждёт склад», незавершённый posting и неразобранная позиция месяца не дают закрыть его;
    позже месяца — не мешают; без них закрытие уходит в сервис."""
    seen = []

    async def service(method, path, user, **kwargs):
        seen.append((method, path))
        return {"blockers": []} if method == "GET" else {"month": "2026-11-01"}

    monkeypatch.setattr(accounting_router, "service_request", service)
    monkeypatch.setattr(settings, "ACCOUNTING_LEDGER_ENABLED", True)
    nov = datetime(2026, 11, 30, 20, 0, tzinfo=timezone.utc)  # 1 декабря по Ташкенту — уже не ноябрь
    request = await db_session.get(Request, NUMBER)
    request.awaiting_stock_at, request.awaiting_stock_by = nov - timedelta(hours=2), EXECUTOR_ID  # 30.11 23:00
    other = await db_session.get(Request, OTHER_NUMBER)
    other.executed_at = nov
    db_session.add(RequestMaterialLine(line_id=str(uuid.uuid4()), request_number=OTHER_NUMBER, material_name="Кран",
                                       qty=1, state="unresolved", added_by=OTHER_ID))
    db_session.add(MaterialPosting(posting_id=str(uuid.uuid4()), request_number=NUMBER, state="prepared",
                                   op_date=nov.date(), lines=[], snapshot={}, lines_hash="x", actor_id=EXECUTOR_ID))
    db_session.add(User(id=7203, telegram_id=97203, first_name="Бухгалтер", roles='["material_accountant"]',
                        active_role="material_accountant", status="approved"))
    await db_session.commit()
    await _act_as(db_session, 7203)
    view = (await client.get("/api/v2/accounting/periods/blockers", params={"month": "2026-11-01"})).json()
    assert view == {"blockers": [{"code": "awaiting_stock", "count": 1}, {"code": "postings_unfinished", "count": 1}]}
    r = await client.post("/api/v2/accounting/periods/close", json={"month": "2026-11-01"})
    assert r.status_code == 409 and [b["code"] for b in r.json()["detail"]["blockers"]] == [
        "awaiting_stock", "postings_unfinished"]
    assert ("POST", "/periods/close") not in seen
    request.awaiting_stock_at = None
    (await db_session.scalars(select(MaterialPosting))).one().state = "applied"
    await db_session.commit()
    assert (await client.post("/api/v2/accounting/periods/close", json={"month": "2026-11-01"})).status_code == 200
    assert seen[-1] == ("POST", "/periods/close")
    dec = (await client.get("/api/v2/accounting/periods/blockers", params={"month": "2026-12-01"})).json()
    assert dec == {"blockers": [{"code": "unresolved_lines", "count": 1}]}  # выполнена 1.12 по Ташкенту
