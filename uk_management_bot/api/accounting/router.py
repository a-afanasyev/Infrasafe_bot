"""Прокси учёта материалов: браузер → UK API → accounting-api (uk-internal).

Права проверяет ядро, каждый маршрут — своё действие `accounting.*`. При
`ACCOUNTING_MODE=off` весь префикс отвечает 404 — снаружи модуля нет; в
`prepare` открыты чтение и справочники, операции со складом — только в `live`.
⚠️ Префикс `/api/v2/accounting` заявить в edge-allowlist обеих площадок ДО
включения режима.

Тела команд в сервис собирает прокси из типизированных моделей: клиент не
может подсунуть ключ проведения, вид операции или снимок заявки.
"""
from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
import re
import uuid
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal, Optional

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, Path, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response

from uk_management_bot.api.accounting.schemas import (
    Account, AccountingStatusOut, CategoryIn, FactsIn, InventoryPostIn, MaterialIn, MaterialPublic, ObjectIssueIn,
    ExportIn, MonthIn, RequestCardOut, PostingRuleIn, PurchaseIn, ReasonIn, ReceiptIn, RedateIn, ReopenIn,
    RequestNeedOut, ResolveIn, SupplierIn, UnitIn, UnresolvedOut, WasteDecisionIn, WasteOut,
)
from uk_management_bot.api.requests.materials import MaterialLinePublic
from uk_management_bot.api.dependencies import require_action
from uk_management_bot.api.rate_limit import limiter
from uk_management_bot.authz import can
from uk_management_bot.config.settings import settings
from uk_management_bot.database.models.user import User
from uk_management_bot.database.session import AsyncSessionLocal
from uk_management_bot.integrations.accounting_client import service_request
from uk_management_bot.services.request_materials import arrived as materials_arrived
from uk_management_bot.services.request_materials import lines as materials
from uk_management_bot.services.request_materials import card, export_xlsx, period_blockers
from uk_management_bot.services.request_materials import resolve as unresolved
from uk_management_bot.services.request_materials import waste
from uk_management_bot.services.request_number_service import REQUEST_NUMBER_PATTERN
from uk_management_bot.utils.business_time import business_today

ATTACHMENT_MAX_BYTES = 8 * 1024 * 1024
ATTACHMENT_TYPES = {"image/jpeg": "jpg", "image/png": "png"}
# Псевдономер загрузок учёта в media-service (`/attachments`): фото накладной и списания.
ATTACHMENT_PREFIX = "rc"
WRITE_RATE_LIMIT = "60/minute"
PathId = Annotated[int, Path(gt=0, lt=2**31)]
OBJECT_ISSUE_NS = uuid.UUID("0b8e6a3d-51f2-4c9e-8a17-3e5d2c1b9f40")


async def _require_enabled() -> None:
    if settings.ACCOUNTING_MODE == "off":
        raise HTTPException(status_code=404, detail="Not Found")


def _require_live() -> None:
    if settings.ACCOUNTING_MODE != "live":
        raise HTTPException(status_code=409, detail="accounting_not_live")


router = APIRouter(dependencies=[Depends(_require_enabled)])
_logger = logging.getLogger(__name__)


@router.get("/status", response_model=AccountingStatusOut)
async def accounting_status(user: User = Depends(require_action("accounting.panel"))):
    """Режим учёта и связь с сервисом — первый запрос учётной панели."""
    try:
        await service_request("GET", "/status", user)
    except HTTPException as exc:
        if exc.status_code not in (502, 503):
            raise
        return AccountingStatusOut(mode=settings.ACCOUNTING_MODE, service="unavailable",
                                   ledger=settings.ACCOUNTING_LEDGER_ENABLED)
    return AccountingStatusOut(mode=settings.ACCOUNTING_MODE, service="ok", ledger=settings.ACCOUNTING_LEDGER_ENABLED,
                               signers=settings.ACCOUNTING_FORM_SIGNERS)


# --- мастер: каталог без цен -------------------------------------------------

@router.get("/catalog", response_model=list[MaterialPublic])
async def executor_catalog(request_number: Optional[str] = Query(default=None, max_length=20),
                           user: User = Depends(require_action("requests.materials.own"))):
    """Справочник со свободным остатком — для черновика мастера. Цен нет (R4)."""
    try:
        return await materials.catalog_for_executor(AsyncSessionLocal, user, request_number)
    except materials.LinesRefused as exc:
        raise HTTPException(status_code=exc.http_status, detail=exc.code) from None


# --- справочники (prepare и live) --------------------------------------------

@router.get("/categories")
async def list_categories(user: User = Depends(require_action("accounting.panel"))):
    return await service_request("GET", "/categories", user)


@router.post("/categories")
@limiter.limit(WRITE_RATE_LIMIT)
async def create_category(request: Request, body: CategoryIn,
                          user: User = Depends(require_action("accounting.catalog.manage"))):
    return await service_request("POST", "/categories", user, json=body.model_dump(mode="json"))


@router.put("/categories/{row_id}")
@limiter.limit(WRITE_RATE_LIMIT)
async def update_category(request: Request, body: CategoryIn, row_id: PathId,
                          user: User = Depends(require_action("accounting.catalog.manage"))):
    return await service_request("PUT", f"/categories/{row_id}", user,
                                 json=body.model_dump(mode="json", exclude_unset=True))


@router.get("/materials")
async def list_materials(user: User = Depends(require_action("accounting.panel"))):
    return await service_request("GET", "/materials", user)


@router.post("/materials")
@limiter.limit(WRITE_RATE_LIMIT)
async def create_material(request: Request, body: MaterialIn,
                          user: User = Depends(require_action("accounting.catalog.manage"))):
    return await service_request("POST", "/materials", user, json=body.model_dump(mode="json"))


@router.put("/materials/{row_id}")
@limiter.limit(WRITE_RATE_LIMIT)
async def update_material(request: Request, body: MaterialIn, row_id: PathId,
                          user: User = Depends(require_action("accounting.catalog.manage"))):
    return await service_request("PUT", f"/materials/{row_id}", user,
                                 json=body.model_dump(mode="json", exclude_unset=True))


@router.post("/materials/{row_id}/photo")
@limiter.limit(WRITE_RATE_LIMIT)
async def upload_material_photo(request: Request, row_id: PathId, file: UploadFile = File(...),
                                user: User = Depends(require_action("accounting.materials.photo"))):
    """Фото позиции «как выглядит на складе». media_id ставит только этот маршрут: клиент
    не может привязать к позиции чужой файл и потом прочитать его через GET фото."""
    await service_request("GET", f"/materials/{row_id}", user)  # 404 до загрузки в media
    media_id = await _upload_image(file, user, "mt")
    return await service_request("PUT", f"/materials/{row_id}/photo", user, json={"media_id": media_id})


@router.delete("/materials/{row_id}/photo")
@limiter.limit(WRITE_RATE_LIMIT)
async def delete_material_photo(request: Request, row_id: PathId,
                                user: User = Depends(require_action("accounting.materials.photo"))):
    return await service_request("PUT", f"/materials/{row_id}/photo", user, json={"media_id": None})


@router.get("/materials/{row_id}/photo")
@limiter.limit(WRITE_RATE_LIMIT)
async def material_photo(request: Request, row_id: PathId,
                         user: User = Depends(require_action("accounting.panel"))):
    from uk_management_bot.api.routes.media_proxy import stream_media_file

    material = await service_request("GET", f"/materials/{row_id}", user)
    media_id = material.get("photo_media_id") if isinstance(material, dict) else None
    if not isinstance(media_id, int):
        raise HTTPException(status_code=404, detail="not_found")
    return await stream_media_file(media_id)


@router.get("/units")
async def list_units(user: User = Depends(require_action("accounting.panel"))):
    return await service_request("GET", "/units", user)


@router.post("/units")
@limiter.limit(WRITE_RATE_LIMIT)
async def create_unit(request: Request, body: UnitIn,
                      user: User = Depends(require_action("accounting.catalog.manage"))):
    return await service_request("POST", "/units", user, json=body.model_dump(mode="json"))


@router.put("/units/{row_id}")
@limiter.limit(WRITE_RATE_LIMIT)
async def update_unit(request: Request, body: UnitIn, row_id: PathId,
                      user: User = Depends(require_action("accounting.catalog.manage"))):
    return await service_request("PUT", f"/units/{row_id}", user, json=body.model_dump(mode="json", exclude_unset=True))


@router.get("/suppliers")
async def list_suppliers(user: User = Depends(require_action("accounting.panel"))):
    return await service_request("GET", "/suppliers", user)


@router.post("/suppliers")
@limiter.limit(WRITE_RATE_LIMIT)
async def create_supplier(request: Request, body: SupplierIn,
                          user: User = Depends(require_action("accounting.catalog.manage"))):
    return await service_request("POST", "/suppliers", user, json=body.model_dump(mode="json"))


@router.put("/suppliers/{row_id}")
@limiter.limit(WRITE_RATE_LIMIT)
async def update_supplier(request: Request, body: SupplierIn, row_id: PathId,
                          user: User = Depends(require_action("accounting.catalog.manage"))):
    return await service_request("PUT", f"/suppliers/{row_id}", user,
                                 json=body.model_dump(mode="json", exclude_unset=True))


# --- склад и операции (live) -------------------------------------------------

@router.get("/stock")
async def get_stock(user: User = Depends(require_action("accounting.stock.read"))):
    return await service_request("GET", "/stock", user)


@router.get("/requests/{request_number}", response_model=RequestCardOut)
@limiter.limit(WRITE_RATE_LIMIT)
async def request_card(request: Request, request_number: str = Path(max_length=20),
                       user: User = Depends(require_action("accounting.stock.read"))):
    """Заявка как основание списания — без жителя: ФИО и телефона нет, телефоны в описании скрыты (Р49)."""
    found = await card.request_card(AsyncSessionLocal, request_number)
    if found is None:
        raise HTTPException(status_code=404, detail="request_not_found")
    return found


@router.get("/requests/{request_number}/issues")
@limiter.limit(WRITE_RATE_LIMIT)
async def request_issues(request: Request, request_number: str,
                         user: User = Depends(require_action("accounting.stock.read"))):
    """Списания по заявке с себестоимостью — только учётным ролям."""
    if not re.fullmatch(REQUEST_NUMBER_PATTERN, request_number):
        raise HTTPException(status_code=422, detail="invalid_request_number")
    return await service_request("GET", "/issues", user, params={"request_number": request_number})


async def _upload_image(file: UploadFile, user: User, prefix: str) -> int:
    """Фото (jpeg/png до 8 МБ) → media-service под псевдономером `<prefix>-…`, как у «Уборки»."""
    from uk_management_bot.integrations import get_media_client
    from uk_management_bot.services.request_media_markers import extract_media_id
    from uk_management_bot.utils.media_sniff import sniff_media_mime

    data = await file.read(ATTACHMENT_MAX_BYTES + 1)
    if not data or len(data) > ATTACHMENT_MAX_BYTES:
        raise HTTPException(status_code=413, detail="attachment_too_large")
    mime = sniff_media_mime(data)
    if mime not in ATTACHMENT_TYPES:
        raise HTTPException(status_code=415, detail="unsupported_attachment_type")
    client = get_media_client()
    if client is None:
        raise HTTPException(status_code=503, detail="media_unavailable")
    number = f"{prefix}-{uuid.uuid4().hex[:12]}"
    try:
        result = await client.upload_report_media(
            request_number=number, file_path=io.BytesIO(data), filename=f"{number}.{ATTACHMENT_TYPES[mime]}",
            report_type="document", uploaded_by=user.id, content_type=mime)
    except httpx.HTTPStatusError as exc:
        # 409 — тот же файл уже загружен (фото работ, накладная): повтор, а не «недоступно».
        if exc.response.status_code == 409:
            raise HTTPException(status_code=409, detail="duplicate_photo") from None
        raise HTTPException(status_code=503, detail="media_unavailable") from None
    except Exception:  # noqa: BLE001 — сеть/отказ media-service = недоступен
        raise HTTPException(status_code=503, detail="media_unavailable") from None
    media_id = extract_media_id(result)
    if media_id is None:
        raise HTTPException(status_code=502, detail="media_rejected")
    return media_id


async def _require_own_attachments(media_ids: list[int], user: User) -> None:
    """ACC-SEC-01: фото списания и скан прихода — только свои загрузки учёта.

    Без этой сверки правило «без фото — только с правом задним числом» и
    «приход без накладной нельзя» обходились выдуманным ID (аудит 2026-12-17).
    Файл обязан существовать и не быть удалённым, быть загрузкой `/attachments`
    (`rc-…`) и принадлежать этому пользователю. media-service недоступен — 503.
    """
    if not media_ids:
        return
    from uk_management_bot.integrations import get_media_client

    client = get_media_client()
    if client is None:
        raise HTTPException(status_code=503, detail="media_unavailable")
    for media_id in dict.fromkeys(media_ids):
        try:
            meta = await client.get_media_meta(media_id)
        except Exception:  # noqa: BLE001 — сеть/отказ media-service = недоступен
            raise HTTPException(status_code=503, detail="media_unavailable") from None
        if (not meta or meta.get("status") != "active"
                or not str(meta.get("request_number") or "").startswith(f"{ATTACHMENT_PREFIX}-")
                or meta.get("uploaded_by_user_id") != user.id):
            raise HTTPException(status_code=422, detail="attachment_not_found")


@router.post("/attachments")
@limiter.limit(WRITE_RATE_LIMIT)
async def upload_attachment(request: Request, file: UploadFile = File(...),
                            user: User = Depends(require_action("accounting.receipts.post"))):
    """Фото накладной."""
    _require_live()
    return {"media_id": await _upload_image(file, user, ATTACHMENT_PREFIX)}


@router.post("/receipts")
@limiter.limit(WRITE_RATE_LIMIT)
async def post_receipt(request: Request, body: ReceiptIn, background: BackgroundTasks,
                       user: User = Depends(require_action("accounting.receipts.post"))):
    _require_live()
    await _require_own_attachments(body.attachment_media_ids, user)
    result = await service_request("POST", "/receipts", user, json=body.model_dump(mode="json"))
    if body.purchase_id:  # D5: мастерам заявок, чья потребность в этой закупке
        background.add_task(_notify_arrived, body.purchase_id, {line.material_id for line in body.lines}, user)
    return result


async def _notify_arrived(purchase_id: int, material_ids: set[int], user: User) -> None:
    try:
        purchase = await service_request("GET", f"/purchases/{purchase_id}", user)
        await materials_arrived.notify(AsyncSessionLocal, purchase, material_ids)
    except Exception as exc:  # noqa: BLE001 — уведомление best-effort, приход уже проведён
        _logger.warning("materials arrived: закупка %s — уведомление не отправлено: %s",
                        purchase_id, getattr(exc, "status_code", type(exc).__name__))


@router.post("/receipts/{doc_id}/reverse")
@limiter.limit(WRITE_RATE_LIMIT)
async def reverse_receipt(request: Request, body: ReasonIn, doc_id: PathId,
                          user: User = Depends(require_action("accounting.issues.reverse"))):
    _require_live()
    return await service_request("POST", f"/receipts/{doc_id}/reverse", user, json=body.model_dump())


# Перенос даты прихода (решение владельца 2026-12-12): бухгалтер материалов и суперадмин;
# правила учёта (открытые месяцы, не позже первой выдачи) проверяет сервис.
@router.post("/receipts/{doc_id}/redate")
@limiter.limit(WRITE_RATE_LIMIT)
async def redate_receipt(request: Request, body: RedateIn, doc_id: PathId,
                         user: User = Depends(require_action("accounting.receipts.redate"))):
    _require_live()
    return await service_request("POST", f"/receipts/{doc_id}/redate", user, json=body.model_dump(mode="json"))


@router.post("/issues/{issue_id}/reverse")
@limiter.limit(WRITE_RATE_LIMIT)
async def reverse_issue(request: Request, body: ReasonIn, issue_id: PathId,
                        user: User = Depends(require_action("accounting.issues.reverse"))):
    _require_live()
    return await service_request("POST", f"/issues/{issue_id}/reverse", user, json=body.model_dump())


# Удаление ошибочных записей (решение владельца 2026-12-12): по умолчанию только
# суперадмин (`accounting.records.delete`), правила учёта проверяет сервис.
_delete = require_action("accounting.records.delete")


@router.post("/issues/{issue_id}/delete")
@limiter.limit(WRITE_RATE_LIMIT)
async def delete_issue(request: Request, body: ReasonIn, issue_id: PathId, user: User = Depends(_delete)):
    _require_live()
    return await service_request("POST", f"/issues/{issue_id}/delete", user, json=body.model_dump())


@router.post("/receipts/{doc_id}/delete")
@limiter.limit(WRITE_RATE_LIMIT)
async def delete_receipt(request: Request, body: ReasonIn, doc_id: PathId, user: User = Depends(_delete)):
    _require_live()
    return await service_request("POST", f"/receipts/{doc_id}/delete", user, json=body.model_dump())


@router.delete("/materials/{row_id}")
@limiter.limit(WRITE_RATE_LIMIT)
async def delete_material(request: Request, row_id: PathId, user: User = Depends(_delete)):
    return await service_request("DELETE", f"/materials/{row_id}", user)


@router.delete("/categories/{row_id}")
@limiter.limit(WRITE_RATE_LIMIT)
async def delete_category(request: Request, row_id: PathId, user: User = Depends(_delete)):
    return await service_request("DELETE", f"/categories/{row_id}", user)


@router.delete("/suppliers/{row_id}")
@limiter.limit(WRITE_RATE_LIMIT)
async def delete_supplier(request: Request, row_id: PathId, user: User = Depends(_delete)):
    return await service_request("DELETE", f"/suppliers/{row_id}", user)


@router.post("/issues/object")
@limiter.limit(WRITE_RATE_LIMIT)
async def post_object_issue(request: Request, body: ObjectIssueIn,
                            user: User = Depends(require_action("accounting.issues.object"))):
    """Списание без заявки: дом, двор или общие расходы УК (Р22, Р45).
    Задним числом или без фото — отдельное право (`accounting.issues.backdate`)."""
    _require_live()
    op_date = body.op_date or business_today()
    if op_date > business_today():
        raise HTTPException(status_code=422, detail="op_date_in_future")
    if (op_date < business_today() or not body.photo_media_ids) and not can(user, "accounting.issues.backdate"):
        raise HTTPException(status_code=403, detail="backdate_not_allowed")
    await _require_own_attachments(body.photo_media_ids, user)
    # Ключ формы клиента — в пространстве пользователя: чужой ключ не подставить.
    key = (uuid.uuid5(OBJECT_ISSUE_NS, f"{user.id}:{body.client_key}") if body.client_key else uuid.uuid4())
    command = {
        "posting_id": str(key), "doc_type": "object", "op_date": op_date.isoformat(),
        "object_kind": body.object_kind, "building_name": body.building_name, "yard_name": body.yard_name,
        "reason": body.reason, "photo_media_ids": body.photo_media_ids, "no_photo_reason": body.no_photo_reason,
        "lines": [{"line_id": str(uuid.uuid5(key, str(index))), "material_id": line.material_id,
                   "qty": str(line.qty)} for index, line in enumerate(body.lines)],
    }
    return await service_request("POST", "/issues/post", user, json=command)


# --- разбор «нет в справочнике» (И10) ---------------------------------------

@router.get("/unresolved", response_model=list[UnresolvedOut])
@limiter.limit(WRITE_RATE_LIMIT)
async def unresolved_queue(request: Request, user: User = Depends(require_action("accounting.issues.resolve"))):
    return await unresolved.list_unresolved(AsyncSessionLocal)


@router.post("/unresolved/{line_id}", response_model=MaterialLinePublic)
@limiter.limit(WRITE_RATE_LIMIT)
async def resolve_unresolved(request: Request, body: ResolveIn, line_id: uuid.UUID,
                             user: User = Depends(require_action("accounting.issues.resolve"))):
    """Сопоставить с материалом (списание датой выполнения), «из старых запасов» или отклонить."""
    try:
        return await unresolved.resolve(AsyncSessionLocal, str(line_id), body.outcome, user,
                                        material_id=body.material_id, qty=body.qty)
    except materials.LinesRefused as exc:
        raise HTTPException(status_code=exc.http_status, detail=exc.code) from None


# --- обрезки (Р29) -----------------------------------------------------------

@router.get("/waste", response_model=list[WasteOut])
@limiter.limit(WRITE_RATE_LIMIT)
async def waste_queue(request: Request, user: User = Depends(require_action("accounting.waste.decide"))):
    return await waste.list_pending(AsyncSessionLocal)


@router.post("/waste/{line_id}", response_model=MaterialLinePublic)
@limiter.limit(WRITE_RATE_LIMIT)
async def decide_waste(request: Request, body: WasteDecisionIn, line_id: uuid.UUID,
                       user: User = Depends(require_action("accounting.waste.decide"))):
    """Подтвердить обрезок (операция `waste` в сервисе) или отклонить."""
    try:
        return await waste.decide(AsyncSessionLocal, str(line_id), body.decision, user, qty=body.qty)
    except materials.LinesRefused as exc:
        raise HTTPException(status_code=exc.http_status, detail=exc.code) from None


@router.get("/waste/{line_id}/photo")
@limiter.limit(WRITE_RATE_LIMIT)
async def waste_photo(request: Request, line_id: uuid.UUID,
                      user: User = Depends(require_action("accounting.waste.decide"))):
    """Фото обрезка — по строке, не по заявке: у бухгалтера доступа к заявке нет."""
    from uk_management_bot.api.routes.media_proxy import stream_media_file
    from uk_management_bot.database.models.request_material import RequestMaterialLine

    async with AsyncSessionLocal() as db:
        line = await db.get(RequestMaterialLine, str(line_id))
    if line is None or line.kind != "waste" or line.photo_media_id is None:
        raise HTTPException(status_code=404, detail="not_found")
    return await stream_media_file(line.photo_media_id)


# --- закупки (3.2, Р31) ------------------------------------------------------

PurchaseStatus = Literal["draft", "pending_approval", "approved", "closed"]
#: Начало ячейки, которое Excel/Calc примет за формулу (CSV injection).
FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r", "\n", "|", "%")


def _cell(value) -> str:
    text = "" if value is None else str(value)
    return f"'{text}" if text.startswith(FORMULA_PREFIXES) else text


@router.get("/purchases")
async def list_purchases(status: Optional[PurchaseStatus] = None,
                         user: User = Depends(require_action("accounting.stock.read"))):
    return await service_request("GET", "/purchases", user, params={"status": status} if status else None)


@router.get("/purchases/needs")
async def purchase_needs(user: User = Depends(require_action("accounting.purchases.manage"))):
    """Сводная потребность (D2): ниже минимума — из сервиса, по заявкам в «Закупе» — из ядра."""
    service = await service_request("GET", "/purchases/deficit", user)
    ordered = set(service.get("ordered_requests") or [])
    requests = [RequestNeedOut(**need, ordered=need["request_number"] in ordered)
                for need in await materials.open_needs(AsyncSessionLocal)]
    return {"deficit": service.get("deficit") or [], "requests": requests}


@router.post("/purchases")
@limiter.limit(WRITE_RATE_LIMIT)
async def create_purchase(request: Request, body: PurchaseIn,
                          user: User = Depends(require_action("accounting.purchases.manage"))):
    _require_live()
    return await service_request("POST", "/purchases", user, json=body.model_dump(mode="json"))


@router.put("/purchases/{purchase_id}")
@limiter.limit(WRITE_RATE_LIMIT)
async def update_purchase(request: Request, body: PurchaseIn, purchase_id: PathId,
                          user: User = Depends(require_action("accounting.purchases.manage"))):
    _require_live()
    return await service_request("PUT", f"/purchases/{purchase_id}", user, json=body.model_dump(mode="json"))


@router.post("/purchases/{purchase_id}/submit")
@limiter.limit(WRITE_RATE_LIMIT)
async def submit_purchase(request: Request, purchase_id: PathId, user: User = Depends(require_action("accounting.purchases.manage"))):
    """На утверждение; в пределах порога и с ценами — утверждается сразу."""
    _require_live()
    return await service_request("POST", f"/purchases/{purchase_id}/submit", user)


@router.post("/purchases/{purchase_id}/close")
@limiter.limit(WRITE_RATE_LIMIT)
async def close_purchase(request: Request, purchase_id: PathId, user: User = Depends(require_action("accounting.purchases.manage"))):
    _require_live()
    return await service_request("POST", f"/purchases/{purchase_id}/close", user)


@router.post("/purchases/{purchase_id}/approve")
@limiter.limit(WRITE_RATE_LIMIT)
async def approve_purchase(request: Request, purchase_id: PathId,
                           user: User = Depends(require_action("accounting.purchases.approve"))):
    _require_live()
    return await service_request("POST", f"/purchases/{purchase_id}/approve", user)


@router.post("/purchases/{purchase_id}/return")
@limiter.limit(WRITE_RATE_LIMIT)
async def return_purchase(request: Request, body: ReasonIn, purchase_id: PathId,
                          user: User = Depends(require_action("accounting.purchases.approve"))):
    _require_live()
    return await service_request("POST", f"/purchases/{purchase_id}/return", user, json=body.model_dump())


@router.get("/purchases/{purchase_id}/export.csv")
async def export_purchase(purchase_id: PathId, user: User = Depends(require_action("accounting.purchases.manage"))):
    """Заказ поставщику: позиции без цен; ячейки-формулы обезврежены."""
    purchase = await service_request("GET", f"/purchases/{purchase_id}", user)
    out = io.StringIO()
    writer = csv.writer(out, delimiter=";")
    writer.writerow(["Материал", "Артикул", "Единица", "Количество"])
    for line in purchase["lines"]:
        writer.writerow([_cell(line["material_name"]), _cell(line["sku"]), _cell(line["purchase_unit"]),
                         _cell(line["qty"])])
    return Response("\ufeff" + out.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="purchase-{purchase_id}.csv"'})


# --- инвентаризация (3.3, design 4.1) ----------------------------------------

async def _in_requests() -> dict[int, Decimal]:
    async with AsyncSessionLocal() as db:
        return await materials.held_by_requests(db)


async def _require_resolved() -> None:
    """Неразобранное «нет в справочнике» со склада взято, а материала у строки нет: недостача
    спишет его, а разбор — второй раз (A15-11). Проверяем на старте (потом склад закрыт
    и сопоставить нельзя) и на проведении — строки могли появиться во время подсчёта."""
    if await unresolved.list_unresolved(AsyncSessionLocal):
        raise HTTPException(status_code=409, detail="unresolved_lines")


async def _with_requests(sheet: dict) -> dict:
    """Ведомость + «сейчас в заявках» для предпросмотра сличения (фиксируется при проведении)."""
    if sheet.get("status") == "counting":
        held = await _in_requests()
        for line in sheet.get("lines") or []:
            line["qty_in_requests"] = str(held.get(line["material_id"], Decimal(0)))
    return sheet


@router.get("/inventories")
async def list_inventories(user: User = Depends(require_action("accounting.stock.read"))):
    return await service_request("GET", "/inventories", user)


@router.get("/inventories/{inventory_id}")
async def get_inventory(inventory_id: PathId, user: User = Depends(require_action("accounting.stock.read"))):
    return await _with_requests(await service_request("GET", f"/inventories/{inventory_id}", user))


@router.post("/inventories")
@limiter.limit(WRITE_RATE_LIMIT)
async def start_inventory(request: Request, user: User = Depends(require_action("accounting.inventory.manage"))):
    """Старт: склад заблокирован — приход и расход закрыты до проведения или снятия."""
    _require_live()
    await _require_resolved()
    return await _with_requests(await service_request("POST", "/inventories", user, json={}))


@router.put("/inventories/{inventory_id}/facts")
@limiter.limit(WRITE_RATE_LIMIT)
async def set_inventory_facts(request: Request, body: FactsIn, inventory_id: PathId,
                              user: User = Depends(require_action("accounting.inventory.manage"))):
    _require_live()
    return await _with_requests(await service_request(
        "PUT", f"/inventories/{inventory_id}/facts", user, json=body.model_dump(mode="json")))


@router.post("/inventories/{inventory_id}/post")
@limiter.limit(WRITE_RATE_LIMIT)
async def post_inventory(request: Request, body: InventoryPostIn, inventory_id: PathId,
                         user: User = Depends(require_action("accounting.inventory.post"))):
    """Проведение: «в заявках» считает ядро в момент проведения (И14), а не клиент."""
    _require_live()
    await _require_resolved()
    held = await _in_requests()
    command = {"in_requests": [{"material_id": mid, "qty": str(qty)} for mid, qty in held.items()],
               **body.model_dump(mode="json")}
    return await service_request("POST", f"/inventories/{inventory_id}/post", user, json=command)


@router.post("/inventories/{inventory_id}/abort")
@limiter.limit(WRITE_RATE_LIMIT)
async def abort_inventory(request: Request, body: ReasonIn, inventory_id: PathId,
                          user: User = Depends(require_action("accounting.inventory.unlock"))):
    """Снять зависшую блокировку (Р54): ведомость отменяется."""
    _require_live()
    return await service_request("POST", f"/inventories/{inventory_id}/abort", user, json=body.model_dump())


# --- бухгалтерия (этап 4.1): правила проводок, пересборка, регистры ------------

def _require_ledger() -> None:
    _require_live()
    if not settings.ACCOUNTING_LEDGER_ENABLED:
        raise HTTPException(status_code=404, detail="Not Found")


def _period(date_from: date, date_to: date) -> dict:
    return {"date_from": date_from.isoformat(), "date_to": date_to.isoformat()}


@router.get("/posting-rules")
async def list_posting_rules(user: User = Depends(require_action("accounting.reports.read"))):
    _require_ledger()
    return await service_request("GET", "/posting-rules", user)


@router.put("/posting-rules/{rule_id}")
@limiter.limit(WRITE_RATE_LIMIT)
async def set_posting_rule(request: Request, body: PostingRuleIn, rule_id: PathId,
                           user: User = Depends(require_action("accounting.periods.close"))):
    """Счета правила меняет бухгалтер; записанные проводки — пересборкой месяца."""
    _require_ledger()
    return await service_request("PUT", f"/posting-rules/{rule_id}", user, json=body.model_dump())


@router.post("/ledger/rebuild")
@limiter.limit(WRITE_RATE_LIMIT)
async def rebuild_ledger(request: Request, body: MonthIn,
                         user: User = Depends(require_action("accounting.periods.close"))):
    _require_ledger()
    return await service_request("POST", "/ledger/rebuild", user, json=body.model_dump(mode="json"))


@router.get("/ledger/journal")
@limiter.limit(WRITE_RATE_LIMIT)
async def ledger_journal(request: Request, date_from: date, date_to: date, account: Optional[Account] = None,
                         offset: int = Query(default=0, ge=0, le=1_000_000),
                         user: User = Depends(require_action("accounting.reports.read"))):
    _require_ledger()
    params = {**_period(date_from, date_to), "offset": offset, **({"account": account} if account else {})}
    return await service_request("GET", "/ledger/journal", user, params=params)


@router.get("/ledger/card")
@limiter.limit(WRITE_RATE_LIMIT)
async def ledger_card(request: Request, account: Account, date_from: date, date_to: date,
                      user: User = Depends(require_action("accounting.reports.read"))):
    _require_ledger()
    return await service_request("GET", "/ledger/card", user, params={**_period(date_from, date_to), "account": account})


@router.get("/ledger/balance")
@limiter.limit(WRITE_RATE_LIMIT)
async def ledger_balance(request: Request, date_from: date, date_to: date, account: Account = "1010",
                         user: User = Depends(require_action("accounting.reports.read"))):
    _require_ledger()
    return await service_request("GET", "/ledger/balance", user,
                                 params={**_period(date_from, date_to), "account": account})


# --- закрытие месяца (4.2, И13): условия ядра здесь, свои — у сервиса ----------

@router.get("/periods")
async def list_periods(user: User = Depends(require_action("accounting.reports.read"))):
    _require_ledger()
    return await service_request("GET", "/periods", user)


@router.get("/periods/blockers")
async def period_blockers_view(month: date, user: User = Depends(require_action("accounting.reports.read"))):
    """Экран «что мешает закрыть»: заявки «ждёт склад», незавершённые posting, неразобранные позиции,
    инвентаризация, сверка K5, порядок месяцев."""
    _require_ledger()
    own = await period_blockers.core_blockers(AsyncSessionLocal, month)
    service = await service_request("GET", "/periods/blockers", user, params={"month": month.isoformat()})
    return {"blockers": own + service["blockers"]}


@router.post("/periods/close")
@limiter.limit(WRITE_RATE_LIMIT)
async def close_period(request: Request, body: MonthIn, user: User = Depends(require_action("accounting.periods.close"))):
    _require_ledger()
    own = await period_blockers.core_blockers(AsyncSessionLocal, body.month)
    if own:  # ponytail: проверка ядра до вызова — заявка, ставшая «ждёт склад» между ними, закрытия не остановит
        raise HTTPException(409, {"code": "period_blocked", "message": "месяц закрыть нельзя", "blockers": own})
    return await service_request("POST", "/periods/close", user, json=body.model_dump(mode="json"))


@router.post("/periods/reopen")
@limiter.limit(WRITE_RATE_LIMIT)
async def reopen_period(request: Request, body: ReopenIn,
                        user: User = Depends(require_action("accounting.periods.close"))):
    _require_ledger()
    return await service_request("POST", "/periods/reopen", user, json=body.model_dump(mode="json"))


# --- выгрузка в «PROFK Учёт» и сверка приходов с ЭСФ (4.3) ----------------------

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _file(content: bytes | str, filename: str, media_type: str) -> Response:
    return Response(content, media_type=media_type, headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@router.get("/exports")
async def list_exports(user: User = Depends(require_action("accounting.periods.close"))):
    _require_ledger()
    return await service_request("GET", "/exports", user)


@router.post("/exports")
@limiter.limit(WRITE_RATE_LIMIT)
async def create_export(request: Request, body: ExportIn,
                        user: User = Depends(require_action("accounting.periods.close"))):
    """Файл закрытого месяца для «PROFK Учёт»: та сторона заменяет период целиком (K9).
    Новая версия — только если месяц переоткрывали после прошлой выгрузки."""
    _require_ledger()
    data = await service_request("POST", "/exports", user, json={"month": body.month.isoformat()})
    stem = f"uk-materials-{body.month:%Y-%m}-v{data['version']}"
    if body.format == "json":
        return _file(json.dumps({"format": "uk-materials-export/1", **data}, ensure_ascii=False), f"{stem}.json",
                     "application/json")
    # openpyxl синхронный и держит книгу в памяти — не в event loop (до 50 000 строк)
    return _file(await run_in_threadpool(export_xlsx.export_xlsx, data), f"{stem}.xlsx", XLSX)


@router.get("/reports/receipts")
@limiter.limit(WRITE_RATE_LIMIT)
async def receipts_report(request: Request, date_from: date, date_to: date,
                          format: Literal["xlsx", "json"] = "json",
                          user: User = Depends(require_action("accounting.reports.read"))):
    """Приходы за период для сверки с ЭСФ: поставщик, ИНН, номер, дата, сумма (сторно — с минусом)."""
    _require_ledger()
    rows = await service_request("GET", "/reports/receipts", user, params=_period(date_from, date_to))
    if format == "json":
        return rows
    return _file(await run_in_threadpool(export_xlsx.receipts_xlsx, rows, date_from, date_to),
                 f"uk-receipts-{date_from:%Y%m%d}-{date_to:%Y%m%d}.xlsx", XLSX)


@router.get("/reports/turnover")
@limiter.limit(WRITE_RATE_LIMIT)
async def turnover_report(request: Request, date_from: date, date_to: date,
                          user: User = Depends(require_action("accounting.reports.read"))):
    """G1 (4.6): оборотная ведомость по материалам — начало, приход, расход, конец."""
    _require_live()
    return await service_request("GET", "/reports/turnover", user, params=_period(date_from, date_to))


@router.get("/reports/consumption")
@limiter.limit(WRITE_RATE_LIMIT)
async def consumption_report(request: Request, date_from: date, date_to: date,
                             group: Literal["object", "executor", "category", "doc_type"],
                             user: User = Depends(require_action("accounting.reports.read"))):
    """G2 (4.6): расход за период (за вычетом сторно) по объекту, исполнителю, категории, виду."""
    _require_live()
    return await service_request("GET", "/reports/consumption", user,
                                 params={**_period(date_from, date_to), "group": group})


SIGNALS_MAX_DAYS = 92  # квартал: принятые заявки + себестоимость за 15 с


@router.get("/reports/signals")
@limiter.limit(WRITE_RATE_LIMIT)
async def signals_report(request: Request, date_from: date, date_to: date,
                         user: User = Depends(require_action("accounting.reports.read"))):
    """Контрольные сигналы H2 (5.2): заявки без материалов и с расходом выше типичного по категории,
    доли отходов и списаний без фото по исполнителям. Сервис первым проверяет период."""
    from uk_management_bot.services.request_analytics.executors import load_accepted
    from uk_management_bot.services.request_analytics.material_costs import get_requests_material_costs
    from uk_management_bot.services.request_analytics.material_signals import category_signals

    _require_live()
    if not date_from <= date_to or (date_to - date_from).days > SIGNALS_MAX_DAYS:
        raise HTTPException(status_code=422, detail="signals_period_too_long")
    executors = await service_request("GET", "/reports/executor-signals", user, params=_period(date_from, date_to))
    async with AsyncSessionLocal() as db:
        rows = await load_accepted(db, date_from, date_to)
        costs = await get_requests_material_costs(db, [r.request_number for r in rows])
    return {**category_signals(rows, costs), "executors": executors,
            "similar_photos": await _similar_photos(date_from, date_to)}


SIMILAR_PHOTOS_TIMEOUT = 10.0  # скан до 20000 хэшей; дольше — отчёт отдаём без этого блока


async def _similar_photos(date_from: date, date_to: date) -> Optional[dict]:
    """Похожие фото в разных заявках (media-service); None — сервис недоступен, остальное не ломаем."""
    from uk_management_bot.integrations import get_media_client
    from uk_management_bot.utils.business_time import business_days_window

    start, end = business_days_window(date_from, date_to)
    try:
        return await asyncio.wait_for(get_media_client().similar_photos(start.isoformat(), end.isoformat()),
                                      SIMILAR_PHOTOS_TIMEOUT)
    except Exception as exc:  # noqa: BLE001 — сигнал необязательный
        _logger.warning("similar photos: media-service не ответил: %s", type(exc).__name__)
        return None


# --- печатные формы (4.4): данные под печать из браузера ---------------------------

@router.get("/forms/receipts")
@limiter.limit(WRITE_RATE_LIMIT)
async def form_receipts(request: Request, date_from: date, date_to: date,
                        user: User = Depends(require_action("accounting.stock.read"))):
    """Приходы за период — выбрать, какой приходный ордер печатать."""
    _require_live()
    return await service_request("GET", "/reports/receipts", user, params=_period(date_from, date_to))


@router.get("/forms/receipts/{doc_id}")
@limiter.limit(WRITE_RATE_LIMIT)
async def form_receipt(request: Request, doc_id: PathId, user: User = Depends(require_action("accounting.stock.read"))):
    _require_live()
    return await service_request("GET", f"/receipts/{doc_id}", user)


@router.get("/forms/issues")
@limiter.limit(WRITE_RATE_LIMIT)
async def form_issues(request: Request, date_from: date, date_to: date,
                      doc_type: Optional[list[Literal["request", "object", "waste", "shortage"]]] = Query(default=None),
                      user: User = Depends(require_action("accounting.stock.read"))):
    """Списания за период — сводный акт (request+object) и акт списания отходов (waste)."""
    _require_live()
    return await service_request("GET", "/issues", user,
                                 params={**_period(date_from, date_to), **({"doc_type": doc_type} if doc_type else {})})
