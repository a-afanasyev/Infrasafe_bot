"""Черновик материалов заявки мастера (design 3.1, Р25) и свободный остаток (развилка 8).

Правки — только своей заявки «В работе»/«Закуп» и только пока нет открытого
проведения (design 2.1): иначе снимок в сервисе и черновик разойдутся.
Цен здесь нет и быть не может (R4): из сервиса берутся название, единица,
штучность и количество на складе.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Optional

from sqlalchemy import and_, func, or_, select

from uk_management_bot.config.settings import settings
from uk_management_bot.database.models.request import Request
from uk_management_bot.database.models.request_material import (
    LINE_OPEN_STATES, POSTING_OPEN_STATES, MaterialPosting, RequestMaterialLine,
)
from uk_management_bot.integrations.accounting_client import service_request
from uk_management_bot.utils.constants import REQUEST_STATUS_IN_PROGRESS, REQUEST_STATUS_PURCHASE
from uk_management_bot.utils.request_workflow import normalize_status
from uk_management_bot.utils.workflow_predicates import status_in_clause

EDITABLE_STATUSES = (REQUEST_STATUS_IN_PROGRESS, REQUEST_STATUS_PURCHASE)
MAX_QTY = Decimal("999999.999")
MAX_LINES_PER_REQUEST = 50
#: Итог для жителя: что списано и что ушло в разбор.
FINAL_STATES = ("posted", "unresolved", "old_stock")
#: Что мастер вносит сам: расход и потребность для «Закупа» (обрезок — своим путём).
LINE_KINDS = ("used", "need")


class LinesRefused(Exception):
    def __init__(self, code: str, http_status: int):
        super().__init__(code)
        self.code, self.http_status = code, http_status


@dataclass(frozen=True)
class CatalogItem:
    id: int
    name: str
    unit: str
    is_integer: bool
    free_qty: Decimal


def _require_live() -> None:
    if settings.ACCOUNTING_MODE != "live":
        raise LinesRefused("accounting_not_live", 409)


def parse_qty(raw, *, is_integer: bool) -> Decimal:
    try:
        qty = Decimal(str(raw))
    except (InvalidOperation, ValueError):
        raise LinesRefused("invalid_qty", 422) from None
    if not qty.is_finite() or qty <= 0 or qty > MAX_QTY or qty != qty.quantize(Decimal("0.001")):
        raise LinesRefused("invalid_qty", 422)
    if is_integer and qty != qty.to_integral_value():
        raise LinesRefused("integer_qty_required", 422)
    return qty


async def _own_request(db, request_number: str, user_id: int) -> Request:
    request = (await db.execute(select(Request).where(Request.request_number == request_number)
                                .with_for_update())).scalar_one_or_none()
    # Чужая заявка — тот же 404, что и несуществующая (IDOR: не подтверждаем номер).
    if request is None or request.executor_id != user_id:
        raise LinesRefused("not_found", 404)
    return request


async def ensure_editable(db, request: Request) -> None:
    if normalize_status(request) not in EDITABLE_STATUSES:
        raise LinesRefused("invalid_status", 409)
    open_posting = (await db.execute(select(MaterialPosting.posting_id).where(
        MaterialPosting.request_number == request.request_number,
        MaterialPosting.state.in_(POSTING_OPEN_STATES)).limit(1))).first()
    if open_posting is not None:
        raise LinesRefused("posting_in_progress", 409)


async def _catalog_item(user, material_id: int) -> dict:
    items = await service_request("GET", "/materials", user, params={"active_only": "true"})
    for item in items:
        if item["id"] == material_id:
            return item
    raise LinesRefused("material_not_found", 404)


async def add_line(session_factory, request_number: str, user, *, material_id: Optional[int],
                   name: Optional[str], qty, kind: str = "used") -> RequestMaterialLine:
    """Строка черновика: материал из справочника либо текстом («нет в справочнике»).

    `kind='need'` — потребность для «Закупа» (D1): не проводится и остаток не держит."""
    _require_live()
    if kind not in LINE_KINDS:
        raise LinesRefused("invalid_kind", 422)
    if material_id is not None:
        item = await _catalog_item(user, material_id)  # сеть — до транзакции ядра
        material_name, unit, is_integer = item["name"], item["unit"], item["is_integer"]
    else:
        material_name = (name or "").strip()
        if not 2 <= len(material_name) <= 300:
            raise LinesRefused("name_required", 422)
        unit, is_integer = None, False
    value = parse_qty(qty, is_integer=is_integer)
    async with session_factory() as db:
        async with db.begin():
            request = await _own_request(db, request_number, user.id)
            await ensure_editable(db, request)
            count = await db.scalar(select(func.count()).select_from(RequestMaterialLine).where(
                RequestMaterialLine.request_number == request_number, RequestMaterialLine.kind == kind,
                RequestMaterialLine.state.in_(LINE_OPEN_STATES)))
            if count >= MAX_LINES_PER_REQUEST:  # лимит на вид: потребность не съедает расход
                raise LinesRefused("too_many_lines", 409)
            line = RequestMaterialLine(line_id=str(uuid.uuid4()), request_number=request_number, kind=kind,
                                       material_id=material_id, material_name=material_name, unit=unit,
                                       qty=value, state="draft", added_by=user.id)
            db.add(line)
        return line


async def remove_line(session_factory, request_number: str, user, line_id: str) -> None:
    _require_live()
    async with session_factory() as db:
        async with db.begin():
            request = await _own_request(db, request_number, user.id)
            await ensure_editable(db, request)
            line = await db.get(RequestMaterialLine, line_id)
            if line is None or line.request_number != request_number or line.state != "draft":
                raise LinesRefused("line_not_found", 404)
            await db.delete(line)


async def list_lines(db, request_number: str) -> list[RequestMaterialLine]:
    return list((await db.execute(select(RequestMaterialLine).where(
        RequestMaterialLine.request_number == request_number, RequestMaterialLine.state != "rejected")
        .order_by(RequestMaterialLine.created_at, RequestMaterialLine.line_id))).scalars())


async def held_by_requests(db, exclude_request: Optional[str] = None) -> dict[int, Decimal]:
    """Внесено в незакрытые заявки по материалам: свободный остаток мастера и
    сличение инвентаризации (И14). Черновик отменённой/закрытой заявки не держит.

    Обрезок, ждущий решения, уже взят со склада, а в учёте ещё числится (A15-11);
    списанное сервисом, но не применённое к заявке из учёта уже ушло (A15-21)."""
    query = (select(RequestMaterialLine.material_id, func.sum(RequestMaterialLine.qty))
             .join(Request, Request.request_number == RequestMaterialLine.request_number)
             .outerjoin(MaterialPosting, MaterialPosting.posting_id == RequestMaterialLine.posting_id)
             .where(or_(and_(RequestMaterialLine.kind == "used",  # потребность остаток не держит
                             RequestMaterialLine.state.in_(LINE_OPEN_STATES)),
                        RequestMaterialLine.state == "waste_pending"),
                    RequestMaterialLine.material_id.is_not(None),
                    or_(MaterialPosting.state.is_(None),
                        MaterialPosting.state.not_in(("posted_external", "reversing"))),
                    or_(RequestMaterialLine.state != "draft", status_in_clause(EDITABLE_STATUSES)))
             .group_by(RequestMaterialLine.material_id))
    if exclude_request:
        query = query.where(RequestMaterialLine.request_number != exclude_request)
    return {mid: Decimal(str(qty)) for mid, qty in (await db.execute(query)).all()}


async def catalog_for_executor(session_factory, user, request_number: Optional[str]) -> list[CatalogItem]:
    """Свободный остаток = склад − черновики других незакрытых заявок (развилка 8).
    Жёсткой брони нет: окончательная проверка — при проведении (Р24)."""
    _require_live()
    items = await service_request("GET", "/materials", user, params={"active_only": "true"})
    stock = {row["material_id"]: Decimal(row["qty"]) for row in await service_request("GET", "/stock", user)}
    async with session_factory() as db:
        own = request_number and await db.scalar(select(Request.request_number).where(
            Request.request_number == request_number, Request.executor_id == user.id))
        # своё не вычитаем; чужой номер ничего не меняет (не раскрываем чужой черновик)
        held = await held_by_requests(db, exclude_request=request_number if own else None)
    return [CatalogItem(id=item["id"], name=item["name"], unit=item["unit"], is_integer=item["is_integer"],
                        free_qty=max(stock.get(item["id"], Decimal(0)) - held.get(item["id"], Decimal(0)),
                                     Decimal(0)))
            for item in items]


NEEDS_LIMIT = 500


async def open_needs(session_factory) -> list[dict]:
    """Потребность заявок в «Закупе» (D2): строки `kind='need'` в черновике."""
    async with session_factory() as db:
        rows = (await db.execute(
            select(RequestMaterialLine).join(Request, Request.request_number == RequestMaterialLine.request_number)
            .where(RequestMaterialLine.kind == "need", RequestMaterialLine.state == "draft",
                   status_in_clause((REQUEST_STATUS_PURCHASE,)))
            .order_by(RequestMaterialLine.request_number, RequestMaterialLine.created_at).limit(NEEDS_LIMIT)
        )).scalars().all()
    return [{"line_id": line.line_id, "request_number": line.request_number, "material_id": line.material_id,
             "material_name": line.material_name, "unit": line.unit, "qty": line.qty} for line in rows]
