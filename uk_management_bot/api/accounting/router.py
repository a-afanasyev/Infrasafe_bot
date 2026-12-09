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

import io
import uuid
from typing import Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.params import Path

from uk_management_bot.api.accounting.schemas import (
    AccountingStatusOut, CategoryIn, MaterialIn, MaterialPublic, ObjectIssueIn, ReasonIn, ReceiptIn, SupplierIn,
)
from uk_management_bot.api.dependencies import require_action
from uk_management_bot.api.rate_limit import limiter
from uk_management_bot.authz import can
from uk_management_bot.config.settings import settings
from uk_management_bot.database.models.user import User
from uk_management_bot.database.session import AsyncSessionLocal
from uk_management_bot.integrations.accounting_client import service_request
from uk_management_bot.services.request_materials import lines as materials
from uk_management_bot.utils.business_time import business_today

ATTACHMENT_MAX_BYTES = 8 * 1024 * 1024
ATTACHMENT_TYPES = {"image/jpeg": "jpg", "image/png": "png"}
WRITE_RATE_LIMIT = "60/minute"
PathId = Path(gt=0, lt=2**31)


async def _require_enabled() -> None:
    if settings.ACCOUNTING_MODE == "off":
        raise HTTPException(status_code=404, detail="Not Found")


def _require_live() -> None:
    if settings.ACCOUNTING_MODE != "live":
        raise HTTPException(status_code=409, detail="accounting_not_live")


router = APIRouter(dependencies=[Depends(_require_enabled)])


@router.get("/status", response_model=AccountingStatusOut)
async def accounting_status(user: User = Depends(require_action("accounting.panel"))):
    """Режим учёта и связь с сервисом — первый запрос учётной панели."""
    try:
        await service_request("GET", "/status", user)
    except HTTPException as exc:
        if exc.status_code not in (502, 503):
            raise
        return AccountingStatusOut(mode=settings.ACCOUNTING_MODE, service="unavailable")
    return AccountingStatusOut(mode=settings.ACCOUNTING_MODE, service="ok")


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
async def create_category(body: CategoryIn, user: User = Depends(require_action("accounting.catalog.manage"))):
    return await service_request("POST", "/categories", user, json=body.model_dump(mode="json"))


@router.put("/categories/{row_id}")
async def update_category(body: CategoryIn, row_id: int = PathId,
                          user: User = Depends(require_action("accounting.catalog.manage"))):
    return await service_request("PUT", f"/categories/{row_id}", user,
                                 json=body.model_dump(mode="json", exclude_unset=True))


@router.get("/materials")
async def list_materials(user: User = Depends(require_action("accounting.panel"))):
    return await service_request("GET", "/materials", user)


@router.post("/materials")
async def create_material(body: MaterialIn, user: User = Depends(require_action("accounting.catalog.manage"))):
    return await service_request("POST", "/materials", user, json=body.model_dump(mode="json"))


@router.put("/materials/{row_id}")
async def update_material(body: MaterialIn, row_id: int = PathId,
                          user: User = Depends(require_action("accounting.catalog.manage"))):
    return await service_request("PUT", f"/materials/{row_id}", user,
                                 json=body.model_dump(mode="json", exclude_unset=True))


@router.get("/suppliers")
async def list_suppliers(user: User = Depends(require_action("accounting.panel"))):
    return await service_request("GET", "/suppliers", user)


@router.post("/suppliers")
async def create_supplier(body: SupplierIn, user: User = Depends(require_action("accounting.catalog.manage"))):
    return await service_request("POST", "/suppliers", user, json=body.model_dump(mode="json"))


@router.put("/suppliers/{row_id}")
async def update_supplier(body: SupplierIn, row_id: int = PathId,
                          user: User = Depends(require_action("accounting.catalog.manage"))):
    return await service_request("PUT", f"/suppliers/{row_id}", user,
                                 json=body.model_dump(mode="json", exclude_unset=True))


# --- склад и операции (live) -------------------------------------------------

@router.get("/stock")
async def get_stock(user: User = Depends(require_action("accounting.stock.read"))):
    return await service_request("GET", "/stock", user)


@router.get("/requests/{request_number}/issues")
async def request_issues(request_number: str, user: User = Depends(require_action("accounting.stock.read"))):
    """Списания по заявке с себестоимостью — только учётным ролям."""
    if len(request_number) > 20:
        raise HTTPException(status_code=422, detail="invalid_request_number")
    return await service_request("GET", "/issues", user, params={"request_number": request_number})


@router.post("/attachments")
@limiter.limit(WRITE_RATE_LIMIT)
async def upload_attachment(request: Request, file: UploadFile = File(...),
                            user: User = Depends(require_action("accounting.receipts.post"))):
    """Фото накладной → media-service (псевдономер `rc-…`, как у «Уборки»)."""
    from uk_management_bot.integrations import get_media_client
    from uk_management_bot.services.request_media_markers import extract_media_id
    from uk_management_bot.utils.media_sniff import sniff_media_mime

    _require_live()
    data = await file.read(ATTACHMENT_MAX_BYTES + 1)
    if not data or len(data) > ATTACHMENT_MAX_BYTES:
        raise HTTPException(status_code=413, detail="attachment_too_large")
    mime = sniff_media_mime(data)
    if mime not in ATTACHMENT_TYPES:
        raise HTTPException(status_code=415, detail="unsupported_attachment_type")
    client = get_media_client()
    if client is None:
        raise HTTPException(status_code=503, detail="media_unavailable")
    number = f"rc-{uuid.uuid4().hex[:12]}"
    try:
        result = await client.upload_report_media(
            request_number=number, file_path=io.BytesIO(data), filename=f"{number}.{ATTACHMENT_TYPES[mime]}",
            report_type="document", uploaded_by=user.id, content_type=mime)
    except Exception:  # noqa: BLE001 — сеть/отказ media-service = недоступен
        raise HTTPException(status_code=503, detail="media_unavailable") from None
    media_id = extract_media_id(result)
    if media_id is None:
        raise HTTPException(status_code=502, detail="media_rejected")
    return {"media_id": media_id}


@router.post("/receipts")
@limiter.limit(WRITE_RATE_LIMIT)
async def post_receipt(request: Request, body: ReceiptIn,
                       user: User = Depends(require_action("accounting.receipts.post"))):
    _require_live()
    return await service_request("POST", "/receipts", user, json=body.model_dump(mode="json"))


@router.post("/receipts/{doc_id}/reverse")
async def reverse_receipt(body: ReasonIn, doc_id: int = PathId,
                          user: User = Depends(require_action("accounting.issues.reverse"))):
    _require_live()
    return await service_request("POST", f"/receipts/{doc_id}/reverse", user, json=body.model_dump())


@router.post("/issues/{issue_id}/reverse")
async def reverse_issue(body: ReasonIn, issue_id: int = PathId,
                        user: User = Depends(require_action("accounting.issues.reverse"))):
    _require_live()
    return await service_request("POST", f"/issues/{issue_id}/reverse", user, json=body.model_dump())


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
    command = {
        "posting_id": str(uuid.uuid4()), "doc_type": "object", "op_date": op_date.isoformat(),
        "object_kind": body.object_kind, "building_name": body.building_name, "yard_name": body.yard_name,
        "reason": body.reason, "photo_media_ids": body.photo_media_ids, "no_photo_reason": body.no_photo_reason,
        "lines": [{"line_id": str(uuid.uuid4()), "material_id": line.material_id, "qty": str(line.qty)}
                  for line in body.lines],
    }
    return await service_request("POST", "/issues/post", user, json=command)
