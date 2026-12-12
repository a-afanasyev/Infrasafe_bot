"""Протокол проведения списания по заявке (design 2.1, шаги 2–4) и доведение.

1. Транзакция ядра: posting `prepared` со снимком строк `draft`, строки → `posting`.
   Пока posting открыт, корзина закрыта для правок (`lines.ensure_editable`).
2. `POST /issues/post` в сервис учёта: ключ = `posting_id`, тело = снимок.
3. Ответ → posting `posted_external`; отказ сервиса → `failed`, строки в `draft`.
4. Шаг 5 (смена статуса + применение) делает раннер: DomainOp `close_material_draft`.

Повтор «Готово» продолжает незавершённый posting с шага 2 тем же ключом —
сервис вернёт прежний результат. Недоступный сервис оставляет `prepared`.

Доведение (фоновая задача API):
* `prepared`, последняя отправка старше 15 мин → спросить сервис по ключу:
  «было» → `posted_external`, «не было» → `failed`. 15 мин ≫ таймаута клиента
  (25 с), поэтому живая отправка с доведением не пересекается.
* `posted_external` старше 30 мин → заявка так и не закрылась (отменена,
  возвращена, переход отклонён): списание сторнируется в сервисе
  (`reversing` → `reversed`), строки снова в черновике. Иначе склад списан
  без заявки навсегда.
"""
from __future__ import annotations

import hashlib
import json
import logging
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import func, select, update

from uk_management_bot.config.settings import settings
from uk_management_bot.database.models.apartment import Apartment
from uk_management_bot.database.models.building import Building
from uk_management_bot.database.models.request import Request
from uk_management_bot.database.models.request_material import (
    POSTING_OPEN_STATES, MaterialPosting, RequestMaterialLine,
)
from uk_management_bot.database.models.user import User
from uk_management_bot.database.models.yard import Yard
from uk_management_bot.integrations.accounting_client import service_request
from uk_management_bot.services.request_materials.close import issued_by_line
from uk_management_bot.utils.business_time import business_today

logger = logging.getLogger(__name__)

#: `prepared` без ответа сервиса дольше этого — фоновая задача спрашивает сервис.
STALE_PREPARED = timedelta(minutes=15)
#: `posted_external` без смены статуса дольше этого — списание сторнируется.
STALE_POSTED = timedelta(minutes=30)
REVERSAL_REASON = "Заявка не закрыта после списания — автоматическое сторно"
#: Что из отказа сервиса можно показать клиенту (мастеру, менеджеру): без денег (R4).
PUBLIC_DETAIL_KEYS = ("code", "material_id", "available")
CODE_MAX = 64


class PostingRefused(Exception):
    """Сервис отказал (нехватка, блокировка, закрытый месяц) или недоступен."""

    def __init__(self, code: str, http_status: int, detail: Optional[dict] = None):
        super().__init__(code)
        self.code, self.http_status, self.detail = code, http_status, detail or {}

    def public_detail(self) -> dict:
        return {key: self.detail[key] for key in PUBLIC_DETAIL_KEYS if key in self.detail} | {"code": self.code}


@dataclass(frozen=True)
class Prepared:
    posting_id: str
    body: dict


def _lines_hash(lines: list[dict]) -> str:
    return hashlib.sha256(json.dumps(lines, sort_keys=True).encode()).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def _snapshot(db, request: Request) -> dict:
    """Снапшот заявки для операции сервиса: сервис ядро не вызывает."""
    building = await db.get(Building, request.building_id) if request.building_id else None
    yard = await db.get(Yard, request.yard_id) if request.yard_id else None
    apartment = await db.get(Apartment, request.apartment_id) if request.apartment_id else None
    executor = await db.get(User, request.executor_id) if request.executor_id else None
    name = " ".join(p for p in (getattr(executor, "first_name", None), getattr(executor, "last_name", None)) if p)
    return {
        "request_number": request.request_number,
        "building_name": building.address[:200] if building else None,
        "yard_name": yard.name if yard else None,
        "apartment": getattr(apartment, "apartment_number", None),
        "executor_id": str(request.executor_id) if request.executor_id else None,
        "executor_name": name[:200] or None,
        "cost_bearer": request.cost_bearer or "uk",
    }


def _body(posting: MaterialPosting) -> dict:
    return {"posting_id": posting.posting_id, "doc_type": "request", "op_date": posting.op_date.isoformat(),
            "lines": posting.lines, **posting.snapshot}


async def prepare(session_factory, request_number: str, actor_id: int,
                  op_date: Optional[date] = None) -> Optional[Prepared]:
    """Шаг 1: открыть posting по строкам `draft` из справочника либо продолжить
    незавершённый. None — проводить нечего (нет материалов из справочника)."""
    async with session_factory() as db:
        async with db.begin():
            request = (await db.execute(select(Request).where(Request.request_number == request_number)
                                        .with_for_update())).scalar_one_or_none()
            if request is None:
                return None
            open_posting = (await db.execute(select(MaterialPosting).where(
                MaterialPosting.request_number == request_number,
                MaterialPosting.state.in_(POSTING_OPEN_STATES)))).scalars().first()
            if open_posting is not None:
                if open_posting.state == "reversing":
                    raise PostingRefused("posting_in_progress", 409)
                if open_posting.state == "prepared":
                    open_posting.sent_at = _now()
                return Prepared(open_posting.posting_id, _body(open_posting))
            drafts = list((await db.execute(select(RequestMaterialLine).where(
                RequestMaterialLine.request_number == request_number, RequestMaterialLine.kind == "used",
                RequestMaterialLine.state == "draft", RequestMaterialLine.material_id.is_not(None))
                .order_by(RequestMaterialLine.created_at, RequestMaterialLine.line_id))).scalars())
            if not drafts:
                return None
            lines = [{"line_id": line.line_id, "material_id": line.material_id,
                      "qty": format(line.qty, "f")} for line in drafts]
            posting = MaterialPosting(posting_id=str(uuid.uuid4()), request_number=request_number,
                                      state="prepared", op_date=op_date or business_today(), lines=lines,
                                      snapshot=await _snapshot(db, request), lines_hash=_lines_hash(lines),
                                      actor_id=actor_id, sent_at=_now())
            db.add(posting)
            for line in drafts:
                line.state, line.posting_id = "posting", posting.posting_id
            return Prepared(posting.posting_id, _body(posting))


async def _release_lines(db, posting_id: str, *, renew_ids: bool = False) -> None:
    """Строки проведения — обратно в черновик. После сторно (`renew_ids`) — с новыми
    line_id: сервис держит `source_line_id` сторнированного списания занятым, и
    повторное проведение тех же id получило бы `line_already_posted`."""
    where = (RequestMaterialLine.posting_id == posting_id, RequestMaterialLine.state == "posting")
    if not renew_ids:
        await db.execute(update(RequestMaterialLine).where(*where).values(state="draft", posting_id=None))
        return
    old_ids = (await db.execute(select(RequestMaterialLine.line_id).where(*where))).scalars().all()
    for old_id in old_ids:
        await db.execute(update(RequestMaterialLine).where(RequestMaterialLine.line_id == old_id)
                         .values(line_id=str(uuid.uuid4()), state="draft", posting_id=None))


async def _fail(session_factory, posting_id: str, error: str) -> None:
    """Отказ сервиса: posting `failed`, строки снова правятся мастером."""
    async with session_factory() as db:
        async with db.begin():
            # Только из `prepared`: параллельный воркер мог успеть записать ответ сервиса.
            done = await db.execute(update(MaterialPosting).where(MaterialPosting.posting_id == posting_id,
                                                                  MaterialPosting.state == "prepared")
                                    .values(state="failed", error=error[:2000]))
            if done.rowcount == 1:
                await _release_lines(db, posting_id)


async def _posted(session_factory, posting_id: str, result) -> None:
    if issued_by_line(result) is None:
        # Списание в сервисе есть, но ответ не по контракту — применить нельзя;
        # posting всё равно фиксируется: доведение сторнирует то, что найдёт.
        logger.error("materials posting %s: ответ сервиса не по контракту", posting_id)
    async with session_factory() as db:
        async with db.begin():
            done = await db.execute(update(MaterialPosting).where(MaterialPosting.posting_id == posting_id,
                                                                  MaterialPosting.state == "prepared")
                                    .values(state="posted_external", result=result, posted_at=_now()))
    if done.rowcount != 1:
        logger.warning("materials posting %s: ответ сервиса пришёл не в состоянии prepared", posting_id)


def _refusal_code(detail: dict) -> str:
    code = detail.get("code")
    return code if isinstance(code, str) and 0 < len(code) <= CODE_MAX else "accounting_refused"


async def send(session_factory, prepared: Prepared, actor) -> None:
    """Шаги 2–3. Отказ сервиса — `PostingRefused` и posting `failed`;
    недоступность — `PostingRefused('accounting_unavailable')`, posting остаётся."""
    try:
        result = await service_request("POST", "/issues/post", actor, json=prepared.body)
    except HTTPException as exc:
        # 404 на POST — не тот адрес/версия сервиса, а не отказ по существу.
        if exc.status_code in (404, 502, 503):
            raise PostingRefused("accounting_unavailable", 503) from None
        detail = exc.detail if isinstance(exc.detail, dict) else {"code": "validation"}
        code = _refusal_code(detail)
        if code == "posting_conflict":
            # Ключ занят другим содержимым — ошибка программы, не пользователя.
            logger.error("materials posting %s: конфликт содержимого ключа", prepared.posting_id)
        await _fail(session_factory, prepared.posting_id, json.dumps(detail, ensure_ascii=False, default=str))
        raise PostingRefused(code, exc.status_code, detail) from None
    await _posted(session_factory, prepared.posting_id, result)


async def post_for_completion(session_factory, request_number: str, actor,
                              op_date: Optional[date] = None) -> Optional[str]:
    """Провести материалы перед «Выполнена»; `posting_id` для команды или None.

    Вне режима `live` материалы не проводятся: черновик заводится только в live,
    а строки «нет в справочнике» закроет сам переход.
    """
    if settings.ACCOUNTING_MODE != "live":
        return None
    prepared = await prepare(session_factory, request_number, actor.id, op_date)
    if prepared is None:
        return None
    if await _state(session_factory, prepared.posting_id) == "prepared":
        await send(session_factory, prepared, actor)
    return prepared.posting_id


async def _state(session_factory, posting_id: str) -> Optional[str]:
    async with session_factory() as db:
        posting = await db.get(MaterialPosting, posting_id)
        return posting.state if posting else None


async def actor_of(session_factory, user_id: int):
    """Пользователь для заголовков автора в сервисе учёта (id и ФИО)."""
    async with session_factory() as db:
        user = await db.get(User, user_id)
    return user or system_actor(user_id)


def system_actor(actor_id: int):
    """Автор для доведения фоновой задачей — тот, кто нажал «Готово»."""
    return SimpleNamespace(id=actor_id, first_name="доведение", last_name=None)


async def _settle_prepared(session_factory, posting: MaterialPosting) -> None:
    try:
        result = await service_request("GET", f"/issues/postings/{posting.posting_id}",
                                       system_actor(posting.actor_id))
    except HTTPException as exc:
        if exc.status_code == 404:
            await _fail(session_factory, posting.posting_id, "not_posted_by_service")
        else:
            logger.warning("materials posting %s: доведение отложено (%s)", posting.posting_id, exc.status_code)
        return
    await _posted(session_factory, posting.posting_id, result)


async def _reverse(session_factory, posting_id: str) -> None:
    """Компенсация `posted_external`: сторно каждого списания, строки → черновик."""
    async with session_factory() as db:
        async with db.begin():
            posting = await db.get(MaterialPosting, posting_id, with_for_update=True)
            if posting is None or posting.state not in ("posted_external", "reversing"):
                return  # раннер успел применить — компенсировать нечего
            posting.state = "reversing"
            issue_ids = list((issued_by_line(posting.result) or {}).values())
            actor = system_actor(posting.actor_id)
    for issue_id in issue_ids:
        try:
            await service_request("POST", f"/issues/{issue_id}/reverse", actor, json={"reason": REVERSAL_REASON})
        except HTTPException as exc:
            # not_found — списание удалил суперадмин (accounting.records.delete): компенсировать нечего
            if not (isinstance(exc.detail, dict) and exc.detail.get("code") in ("already_reversed", "not_found")):
                logger.error("materials posting %s: сторно %s не прошло (%s)", posting_id, issue_id, exc.status_code)
                return  # остаётся `reversing` — повтор в следующем цикле
    async with session_factory() as db:
        async with db.begin():
            done = await db.execute(update(MaterialPosting).where(MaterialPosting.posting_id == posting_id,
                                                                  MaterialPosting.state == "reversing")
                                    .values(state="reversed", error="reversed: request not completed"))
            if done.rowcount == 1:
                await _release_lines(db, posting_id, renew_ids=True)
    logger.warning("materials posting %s: заявка не закрылась — списание сторнировано", posting_id)


async def reconcile_stale(session_factory, now: Optional[datetime] = None) -> int:
    """Доведение зависших проведений (см. докстринг модуля). Возвращает их число."""
    now = now or _now()
    async with session_factory() as db:
        prepared = list((await db.execute(select(MaterialPosting).where(
            MaterialPosting.state == "prepared",
            func.coalesce(MaterialPosting.sent_at, MaterialPosting.created_at) < now - STALE_PREPARED))).scalars())
        stuck = list((await db.execute(select(MaterialPosting.posting_id).where(
            (MaterialPosting.state == "reversing")
            | ((MaterialPosting.state == "posted_external") & (MaterialPosting.posted_at < now - STALE_POSTED)))
        )).scalars())
    for posting in prepared:
        await _settle_prepared(session_factory, posting)
    for posting_id in stuck:
        await _reverse(session_factory, posting_id)
    return len(prepared) + len(stuck)


async def with_posting(session_factory, request_number: str, principal, command, actor):
    """Команда «Выполнена» с проведёнными материалами (пути без фото: PATCH канбана).

    Проводка — только после сухого прогона канона: недопустимый переход не
    должен списать склад. Ошибку перехода вернёт сам `run_command`; если статус
    успел смениться между прогоном и переходом, списание сторнирует доведение.
    """
    from dataclasses import replace

    from uk_management_bot.services.workflow_runner import preflight_command_async

    if settings.ACCOUNTING_MODE != "live" or command.payload.get("no_visit_reason") is not None:
        return command
    pre = await preflight_command_async(session_factory, request_number, principal, command)
    if pre.error is not None:
        return command
    posting_id = await post_for_completion(session_factory, request_number, actor)
    return replace(command, payload={**command.payload, "posting_id": posting_id}) if posting_id else command
