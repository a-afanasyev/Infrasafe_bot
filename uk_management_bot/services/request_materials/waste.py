"""Обрезки (design 3.1, 4; Р29): мастер фиксирует, учётная роль решает.

* Мастер, своя заявка «В работе»/«Закуп»: материал из справочника, количество,
  обязательное фото → строка `kind='waste'`, `waste_pending`; остаток не меняется.
  Ключ попытки клиента → `line_id` (uuid5): повтор после таймаута не заводит вторую строку.
* Менеджер/инженер/бухгалтер (`accounting.waste.decide`): подтвердить — операция
  `waste` в сервисе (ключ uuid5 от `line_id`, дата — день решения), строка
  `waste_posted`; отклонить — `rejected`. Как и разбор «нет в справочнике»:
  перед решением сервис спрашивается по ключу, потерянный ответ подтягивается.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Literal

from sqlalchemy import func, select

from uk_management_bot.database.models.request import Request
from uk_management_bot.database.models.request_material import RequestMaterialLine
from uk_management_bot.services.executor_completion import (
    CompletionRefused, upload_executor_photo, validate_completion_photo,
)
from uk_management_bot.services.request_materials.close import comment_row, issued_by_line
from uk_management_bot.services.request_materials.lines import (
    LINE_OPEN_STATES, MAX_LINES_PER_REQUEST, LinesRefused, _catalog_item, _own_request, _require_live,
    ensure_editable, parse_qty,
)
from uk_management_bot.services.request_materials.posting import _snapshot
from uk_management_bot.services.request_materials.resolve import (
    QUEUE_LIMIT, call_service, catalog_by_id, existing_posting, issued_row,
)
from uk_management_bot.utils.business_time import business_today

Decision = Literal["confirm", "reject"]
WASTE_LINE_NS = uuid.UUID("a3c4e5f6-1b2d-4e8f-9a7c-5d6e7f8091a2")
WASTE_POSTING_NS = uuid.UUID("c7d8e9f0-2a3b-4c5d-8e9f-0a1b2c3d4e5f")
MATERIALS_PHOTO = "materials_photo"


def posting_key(line_id: str) -> str:
    return str(uuid.uuid5(WASTE_POSTING_NS, line_id))


async def _check_line_limit(db, request_number: str) -> None:
    count = await db.scalar(select(func.count()).select_from(RequestMaterialLine).where(
        RequestMaterialLine.request_number == request_number,
        RequestMaterialLine.state.in_(LINE_OPEN_STATES + ("waste_pending",))))
    if count >= MAX_LINES_PER_REQUEST:
        raise LinesRefused("too_many_lines", 409)


def _replayed(line: RequestMaterialLine, request_number: str) -> RequestMaterialLine:
    if line.request_number != request_number or line.kind != "waste":
        raise LinesRefused("idempotency_key_reused", 409)
    return line


async def add_waste(session_factory, request_number: str, user, *, material_id: int, qty, photo: bytes,
                    attempt_key: str) -> RequestMaterialLine:
    _require_live()
    try:
        line_id = str(uuid.uuid5(WASTE_LINE_NS, f"{user.id}:{uuid.UUID(attempt_key)}"))
    except ValueError:
        raise LinesRefused("invalid_idempotency_key", 422) from None
    item = await _catalog_item(user, material_id)
    value = parse_qty(qty, is_integer=item["is_integer"])
    async with session_factory() as db:
        async with db.begin():
            existing = await db.get(RequestMaterialLine, line_id)  # повтор — даже если заявка уже закрыта
            if existing is None:
                await ensure_editable(db, await _own_request(db, request_number, user.id))
                await _check_line_limit(db, request_number)  # до загрузки: отказ не оставит фото-сироту
    if existing is not None:
        return _replayed(existing, request_number)  # повтор попытки — без второй загрузки
    try:
        # Псевдономер, как у накладных (`rc-…`): фото обрезка не попадает в галерею заявки
        # и `/media/{id}/file` (там доступ по заявке), его открывает только учётная панель.
        media_id = await upload_executor_photo(f"ws-{line_id.replace('-', '')[:16]}", user.id, photo,
                                               validate_completion_photo(photo),
                                               category=MATERIALS_PHOTO, name_suffix="waste")
    except CompletionRefused as exc:
        raise LinesRefused(exc.code, exc.http_status) from None
    async with session_factory() as db:
        async with db.begin():
            await ensure_editable(db, await _own_request(db, request_number, user.id))
            existing = await db.get(RequestMaterialLine, line_id)
            if existing is not None:
                return _replayed(existing, request_number)
            await _check_line_limit(db, request_number)
            line = RequestMaterialLine(line_id=line_id, request_number=request_number, kind="waste",
                                       material_id=material_id, material_name=item["name"], unit=item["unit"],
                                       qty=value, state="waste_pending", photo_media_id=media_id, added_by=user.id)
            db.add(line)
        return line


async def list_pending(session_factory) -> list[dict]:
    async with session_factory() as db:
        rows = (await db.execute(
            select(RequestMaterialLine, Request.address)
            .join(Request, Request.request_number == RequestMaterialLine.request_number, isouter=True)
            .where(RequestMaterialLine.kind == "waste", RequestMaterialLine.state == "waste_pending")
            .order_by(RequestMaterialLine.created_at, RequestMaterialLine.line_id).limit(QUEUE_LIMIT))).all()
    return [{"line_id": line.line_id, "request_number": line.request_number, "material_id": line.material_id,
             "name": line.material_name, "unit": line.unit, "qty": line.qty, "photo_media_id": line.photo_media_id,
             "created_at": line.created_at, "address": address} for line, address in rows]


def _mark_posted(line: RequestMaterialLine, qty, issue_id: int) -> None:
    line.qty, line.state, line.issue_id = qty, "waste_posted", issue_id
    line.posted_at = datetime.now(timezone.utc)


async def decide(session_factory, line_id: str, decision: Decision, actor, *, qty=None) -> RequestMaterialLine:
    _require_live()
    key = posting_key(line_id)
    existing = await existing_posting(actor, key)  # сеть — до блокировки строки
    catalog = await catalog_by_id(actor) if decision == "confirm" and existing is None else {}
    async with session_factory() as db:
        async with db.begin():
            line = (await db.execute(select(RequestMaterialLine).where(RequestMaterialLine.line_id == line_id)
                                     .with_for_update())).scalar_one_or_none()
            if line is None or line.kind != "waste":
                raise LinesRefused("not_found", 404)
            if line.state != "waste_pending":
                raise LinesRefused("already_resolved", 409)
            label = f"«{line.material_name}» — {line.qty.normalize():f} {line.unit or ''}".rstrip()  # html-raw: в БД
            if existing is not None:
                row = issued_row(existing, line_id)
                if row is None:
                    raise LinesRefused("posting_result_invalid", 502)
                _mark_posted(line, parse_qty(row["qty"], is_integer=False), int(row["issue_id"]))
            elif decision == "reject":
                line.state = "rejected"
                db.add(comment_row(line.request_number, actor.id, f"Обрезок {label} — отклонён"))  # html-raw: в БД
                return line
            else:
                material = catalog.get(line.material_id)
                if material is None:
                    raise LinesRefused("material_not_found", 404)
                value = parse_qty(line.qty if qty is None else qty, is_integer=bool(material.get("is_integer")))
                request = await db.get(Request, line.request_number)
                if request is None:
                    raise LinesRefused("not_found", 404)
                body = {"posting_id": key, "doc_type": "waste", "op_date": business_today().isoformat(),
                        "photo_media_ids": [line.photo_media_id] if line.photo_media_id else [],
                        "lines": [{"line_id": line_id, "material_id": line.material_id, "qty": str(value)}],
                        **await _snapshot(db, request)}
                issue_id = (issued_by_line(await call_service("POST", "/issues/post", actor, json=body))
                            or {}).get(line_id)
                if issue_id is None:
                    raise LinesRefused("posting_result_invalid", 502)
                _mark_posted(line, value, issue_id)
                db.add(comment_row(line.request_number, actor.id,
                                   f"Обрезок {label} — списан в отходы ({value.normalize():f})"))  # html-raw: в БД
                return line
    # Списание уже было (ответ потерялся) — подтянуто и закоммичено; решение не принято.
    raise LinesRefused("already_resolved", 409)
