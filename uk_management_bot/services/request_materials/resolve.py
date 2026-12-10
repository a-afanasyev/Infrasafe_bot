"""Разбор позиций «нет в справочнике» (design 4, И10).

Мастер вписал материал текстом — после выполнения строка `unresolved`. Исходы:

* `material` — сопоставить с материалом справочника: списание датой выполнения
  заявки (И13). Ключ проведения — uuid5 от `line_id`;
* `old_stock` — «из старых запасов, без списания»: без операции и себестоимости,
  в отчётах отдельной строкой;
* `rejected` — позиция ошибочная.

Неоднозначный исход (сервис провёл, ответ потерян) не оставляет сироту: перед
любым решением сервис спрашивается по ключу строки, найденное списание
подтягивается в строку, и разборщик получает `already_resolved`. Каждое решение
— внутренний комментарий в истории заявки: кто, что и из чего.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Literal, Optional

from fastapi import HTTPException
from sqlalchemy import select

from uk_management_bot.config.settings import settings
from uk_management_bot.database.models.request import Request
from uk_management_bot.database.models.request_material import RequestMaterialLine
from uk_management_bot.integrations.accounting_client import service_request
from uk_management_bot.services.request_materials.close import comment_row, issued_by_line
from uk_management_bot.services.request_materials.lines import LinesRefused, parse_qty
from uk_management_bot.services.request_materials.posting import _refusal_code, _snapshot
from uk_management_bot.utils.business_time import business_date_of

Outcome = Literal["material", "old_stock", "rejected"]
#: Пространство ключей проведения разбора (uuid5 от line_id).
RESOLVE_NS = uuid.UUID("6f1b8e52-3c1d-4a7e-9a0b-2d4c5e6f7a81")
QUEUE_LIMIT = 200
OUTCOME_TEXT = {"old_stock": "из старых запасов, без списания", "rejected": "отклонена"}


def posting_key(line_id: str) -> str:
    return str(uuid.uuid5(RESOLVE_NS, line_id))


async def list_unresolved(session_factory) -> list[dict]:
    async with session_factory() as db:
        rows = (await db.execute(
            select(RequestMaterialLine, Request.executed_at, Request.address)
            .join(Request, Request.request_number == RequestMaterialLine.request_number, isouter=True)
            .where(RequestMaterialLine.state == "unresolved")
            .order_by(RequestMaterialLine.created_at, RequestMaterialLine.line_id).limit(QUEUE_LIMIT))).all()
    return [{"line_id": line.line_id, "request_number": line.request_number, "name": line.material_name,
             "qty": line.qty, "executed_at": executed_at, "address": address}
            for line, executed_at, address in rows]


async def call_service(method: str, path: str, actor, **kwargs):
    """Вызов сервиса с ошибками в кодах ядра (`LinesRefused`)."""
    try:
        return await service_request(method, path, actor, **kwargs)
    except HTTPException as exc:
        if exc.status_code in (502, 503) or (exc.status_code == 404 and method == "POST"):
            raise LinesRefused("accounting_unavailable", 503) from None
        detail = exc.detail if isinstance(exc.detail, dict) else {"code": "validation"}
        raise LinesRefused(_refusal_code(detail), exc.status_code) from None


async def existing_posting(actor, key: str) -> Optional[dict]:
    """Проведение по ключу, если сервис его уже провёл (ответ мог потеряться)."""
    try:
        return await service_request("GET", f"/issues/postings/{key}", actor)
    except HTTPException as exc:
        if exc.status_code == 404:
            return None
        raise LinesRefused("accounting_unavailable", 503) from None


def issued_row(result, line_id: str) -> Optional[dict]:
    rows = (result or {}).get("issues") if isinstance(result, dict) else None
    return next((row for row in rows or [] if str(row.get("line_id")) == line_id), None)


async def catalog_by_id(actor) -> dict[int, dict]:
    return {m["id"]: m for m in await call_service("GET", "/materials", actor) if isinstance(m, dict) and "id" in m}


def _mark_posted(line: RequestMaterialLine, material: dict, qty, issue_id: int) -> None:
    line.material_id, line.material_name = material["id"], str(material.get("name", line.material_name))[:300]
    line.unit, line.qty, line.state, line.issue_id = material.get("unit"), qty, "posted", issue_id
    line.posted_at = datetime.now(timezone.utc)


async def _locked_unresolved(db, line_id: str) -> RequestMaterialLine:
    line = (await db.execute(select(RequestMaterialLine).where(RequestMaterialLine.line_id == line_id)
                             .with_for_update())).scalar_one_or_none()
    if line is None:
        raise LinesRefused("not_found", 404)
    if line.state != "unresolved":
        raise LinesRefused("already_resolved", 409)
    return line


async def resolve(session_factory, line_id: str, outcome: Outcome, actor, *,
                  material_id: Optional[int] = None, qty=None) -> RequestMaterialLine:
    if settings.ACCOUNTING_MODE != "live":
        raise LinesRefused("accounting_not_live", 409)
    if outcome == "material" and material_id is None:
        raise LinesRefused("material_required", 422)
    # Сеть — до транзакции: строку держим под блокировкой только на время проведения.
    existing = await existing_posting(actor, posting_key(line_id))
    catalog = await catalog_by_id(actor) if outcome == "material" or existing else {}
    async with session_factory() as db:
        async with db.begin():
            line = await _locked_unresolved(db, line_id)
            original = f"«{line.material_name}» — {line.qty.normalize():f}"  # html-raw: комментарий в БД
            if existing is not None:
                row = issued_row(existing, line_id)
                if row is None or int(row.get("material_id", 0)) not in catalog:
                    raise LinesRefused("posting_result_invalid", 502)
                _mark_posted(line, catalog[int(row["material_id"])], parse_qty(row["qty"], is_integer=False),
                             int(row["issue_id"]))
                raise_after = LinesRefused("already_resolved", 409)
            elif outcome != "material":
                line.state = outcome
                db.add(comment_row(line.request_number, actor.id,
                                   f"Разбор материалов: {original} — {OUTCOME_TEXT[outcome]}"))  # html-raw: в БД
                return line
            else:
                material = catalog.get(material_id)
                if material is None or not material.get("is_active", True):
                    raise LinesRefused("material_not_found", 404)
                qty = parse_qty(line.qty if qty is None else qty, is_integer=bool(material.get("is_integer")))
                request = await db.get(Request, line.request_number)
                if request is None:
                    raise LinesRefused("not_found", 404)
                if request.executed_at is None:
                    raise LinesRefused("executed_at_missing", 409)  # дата списания = день выполнения (И13)
                body = {"posting_id": posting_key(line_id), "doc_type": "request",
                        "op_date": business_date_of(request.executed_at).isoformat(),
                        "lines": [{"line_id": line_id, "material_id": material_id, "qty": str(qty)}],
                        **await _snapshot(db, request)}
                issue_id = (issued_by_line(await call_service("POST", "/issues/post", actor, json=body)) or {}).get(line_id)
                if issue_id is None:
                    raise LinesRefused("posting_result_invalid", 502)
                _mark_posted(line, material, qty, issue_id)
                db.add(comment_row(line.request_number, actor.id,
                                   f"Разбор материалов: {original} → {line.material_name} — "  # html-raw: в БД
                                   f"{qty.normalize():f} {line.unit or ''}".rstrip()))
                return line
    raise raise_after
