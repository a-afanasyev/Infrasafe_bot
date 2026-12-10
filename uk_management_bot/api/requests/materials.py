"""Материалы заявки («Материалы v2», PR 2.3): черновик мастера и «за чей счёт».

Префикс `/api/v2/requests` (заявлен в edge-allowlist обеих площадок). Цен
здесь нет ни в одном ответе (R4): цены и себестоимость — только в учётной
панели (`/api/v2/accounting`). Логика — `services/request_materials`.
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from uk_management_bot.api.dependencies import get_current_user, get_db, require_action
from uk_management_bot.api.dependencies_access import check_request_access
from uk_management_bot.api.rate_limit import limiter
from uk_management_bot.authz import can
from uk_management_bot.config.settings import settings
from uk_management_bot.database.models.request import Request as RequestModel
from uk_management_bot.database.models.request_material import (
    POSTING_OPEN_STATES, MaterialPosting, RequestMaterialLine,
)
from uk_management_bot.database.models.user import User
from uk_management_bot.database.session import AsyncSessionLocal
from uk_management_bot.services.executor_completion import COMPLETION_PHOTO_MAX_BYTES
from uk_management_bot.services.request_materials import lines as materials
from uk_management_bot.services.request_materials import waste

router = APIRouter()

MATERIALS_RATE_LIMIT = "60/minute"


class MaterialLinePublic(BaseModel):
    """Строка материалов заявки без денег — видна мастеру, менеджеру, жителю."""

    model_config = ConfigDict(from_attributes=True)
    line_id: str
    kind: str
    material_id: Optional[int]
    material_name: str
    unit: Optional[str]
    qty: Decimal
    state: str
    created_at: Optional[datetime]


class MaterialLineIn(BaseModel):
    material_id: Optional[int] = Field(default=None, gt=0, lt=2**31)
    name: Optional[str] = Field(default=None, max_length=300)
    qty: Decimal
    kind: Literal["used", "need"] = "used"


class CostBearerIn(BaseModel):
    cost_bearer: Literal["uk", "resident", "contractor_warranty"]


class CostBearerOut(BaseModel):
    cost_bearer: str


async def _require_enabled() -> None:
    """Учёт выключен — правок материалов снаружи нет (как у прокси `/accounting`)."""
    if settings.ACCOUNTING_MODE == "off":
        raise HTTPException(status_code=404, detail="Not Found")


def _refused(exc: materials.LinesRefused) -> HTTPException:
    return HTTPException(status_code=exc.http_status, detail=exc.code)


@router.get("/{request_number}/materials", response_model=list[MaterialLinePublic])
async def list_request_materials(request_number: str, db: AsyncSession = Depends(get_db),
                                 user: User = Depends(get_current_user)):
    """Материалы заявки (черновик, проведённые, «нет в справочнике»)."""
    request = await check_request_access(request_number, db, user)
    lines = await materials.list_lines(db, request_number)
    # Черновик видят мастер заявки и персонал; житель — только итог (списано / «нет в справочнике»).
    if request.executor_id == user.id or can(user, "requests.cost_bearer.set") or can(user, "accounting.stock.read"):
        return lines
    return [line for line in lines if line.state in materials.FINAL_STATES]


@router.post("/{request_number}/materials", response_model=MaterialLinePublic, status_code=201,
             dependencies=[Depends(_require_enabled)])
@limiter.limit(MATERIALS_RATE_LIMIT)
async def add_request_material(request: Request, request_number: str, body: MaterialLineIn,
                               user: User = Depends(require_action("requests.materials.own"))):
    """Мастер: строка черновика — материал из справочника (`material_id`) либо
    текстом (`name`, «нет в справочнике»); `kind='need'` — потребность для «Закупа». 404 — не своя заявка; 409
    `invalid_status` / `posting_in_progress` / `accounting_not_live`; 422 `invalid_qty`."""
    if (body.material_id is None) == (body.name is None):
        raise HTTPException(status_code=422, detail="material_or_name_required")
    try:
        return await materials.add_line(AsyncSessionLocal, request_number, user, material_id=body.material_id,
                                        name=body.name, qty=body.qty, kind=body.kind)
    except materials.LinesRefused as exc:
        raise _refused(exc) from None


@router.delete("/{request_number}/materials/{line_id}", status_code=204,
               dependencies=[Depends(_require_enabled)])
@limiter.limit(MATERIALS_RATE_LIMIT)
async def remove_request_material(request: Request, request_number: str, line_id: str,
                                  user: User = Depends(require_action("requests.materials.own"))):
    try:
        await materials.remove_line(AsyncSessionLocal, request_number, user, line_id)
    except materials.LinesRefused as exc:
        raise _refused(exc) from None


@router.post("/{request_number}/materials/waste", response_model=MaterialLinePublic, status_code=201,
             dependencies=[Depends(_require_enabled)])
@limiter.limit(MATERIALS_RATE_LIMIT)
async def add_request_waste(request: Request, request_number: str,
                            material_id: int = Form(..., gt=0, lt=2**31),
                            qty: str = Form(..., max_length=20),
                            idempotency_key: str = Form(..., max_length=64),
                            photo: UploadFile = File(..., description="Фото обрезка: JPEG/PNG, до 8 МиБ"),
                            user: User = Depends(require_action("requests.materials.own"))):
    """Мастер: зафиксировать обрезок с фото (Р29) — ждёт решения учётной роли,
    остаток не меняется. Повтор с тем же `idempotency_key` — та же строка."""
    photo_bytes = await photo.read(COMPLETION_PHOTO_MAX_BYTES + 1)
    try:
        return await waste.add_waste(AsyncSessionLocal, request_number, user, material_id=material_id, qty=qty,
                                     photo=photo_bytes, attempt_key=idempotency_key)
    except materials.LinesRefused as exc:
        raise _refused(exc) from None


@router.get("/{request_number}/cost-bearer", response_model=CostBearerOut,
            dependencies=[Depends(_require_enabled)])
async def get_cost_bearer(request_number: str, db: AsyncSession = Depends(get_db),
                          user: User = Depends(require_action("requests.cost_bearer.set"))):
    request = (await db.execute(select(RequestModel).where(RequestModel.request_number == request_number))
               ).scalar_one_or_none()
    if request is None:
        raise HTTPException(status_code=404, detail="not_found")
    return CostBearerOut(cost_bearer=request.cost_bearer or "uk")


@router.put("/{request_number}/cost-bearer", response_model=CostBearerOut,
            dependencies=[Depends(_require_enabled)])
async def set_cost_bearer(request_number: str, body: CostBearerIn, db: AsyncSession = Depends(get_db),
                          user: User = Depends(require_action("requests.cost_bearer.set"))):
    """Менеджер: за чей счёт материалы (Р46). Пока идёт проведение — 409:
    снимок для сервиса учёта уже собран."""
    request = (await db.execute(select(RequestModel).where(RequestModel.request_number == request_number)
                                .with_for_update())).scalar_one_or_none()
    if request is None:
        raise HTTPException(status_code=404, detail="not_found")
    open_posting = (await db.execute(select(MaterialPosting.posting_id).where(
        MaterialPosting.request_number == request_number,
        MaterialPosting.state.in_(POSTING_OPEN_STATES)).limit(1))).first()
    if open_posting is not None:
        raise HTTPException(status_code=409, detail="posting_in_progress")
    # После списания плательщик уже в документах сервиса — смена разъехала бы учёт и карточку.
    posted = (await db.execute(select(RequestMaterialLine.line_id).where(
        RequestMaterialLine.request_number == request_number,
        RequestMaterialLine.state.in_(("posted", "waste_posted"))).limit(1))).first()
    if posted is not None and body.cost_bearer != request.cost_bearer:
        raise HTTPException(status_code=409, detail="cost_bearer_locked")
    request.cost_bearer = body.cost_bearer
    await db.commit()
    return CostBearerOut(cost_bearer=request.cost_bearer)
