from datetime import date
from typing import Literal

import httpx
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from uk_management_bot.api.dependencies import get_db, require_action
from uk_management_bot.api.rate_limit import limiter
from uk_management_bot.config.settings import settings
from uk_management_bot.database.models.apartment import Apartment
from uk_management_bot.database.models.user import User

router = APIRouter()
# 4.5: чтение (баланс, счёт, история загрузок) — payments.read, загрузка и (де)активация — payments.manage.
staff = require_action("payments.manage")
reader = require_action("payments.read")
MAX_BYTES = 5 * 1024 * 1024


async def service_request(method, path, user, **kwargs):
    if not settings.PAYMENT_SERVICE_TOKEN:
        raise HTTPException(503, "Сервис контроля платежей не настроен")
    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=False) as client:
            response = await client.request(method, f"{settings.PAYMENT_SERVICE_URL.rstrip('/')}{path}",
                                            headers={"X-Service-Token": settings.PAYMENT_SERVICE_TOKEN,
                                                     "X-Actor-Id": str(user.id)}, **kwargs)
    except httpx.HTTPError as exc:
        raise HTTPException(503, "Сервис контроля платежей недоступен") from exc
    if response.status_code in (400, 404, 409, 422):
        try:
            detail = response.json().get("detail", "Ошибка проверки данных")
        except ValueError:
            detail = "Ошибка проверки данных"
        raise HTTPException(response.status_code, detail)
    if not response.is_success:
        raise HTTPException(503, "Сервис контроля платежей недоступен")
    try:
        return response.json()
    except ValueError as exc:
        raise HTTPException(502, "Некорректный ответ сервиса контроля платежей") from exc


def _balance_fields(data) -> tuple[str, object]:
    """Ответ сервиса по счёту → (status, current); неожиданный формат → 502.

    A9-P2-8(c): раньше ``data["status"]`` на ответе без ключа (или не-dict)
    падал KeyError → 500. 502 здесь — тот же класс, что «ответ не JSON».
    """
    if not isinstance(data, dict) or not isinstance(data.get("status"), str):
        raise HTTPException(502, "Некорректный ответ сервиса контроля платежей")
    return data["status"], data.get("current")


@router.get("/apartments/{apartment_id}")
async def apartment_balance(apartment_id: int, user: User = Depends(reader), db: AsyncSession = Depends(get_db)):
    apartment = await db.get(Apartment, apartment_id)
    if apartment is None:
        raise HTTPException(404, "Apartment not found")
    number = apartment.account_number
    result = {"account_number": number, "status": "no_account", "current": None}
    if not number:
        return result
    # A9-P2-8(c): HTTP к сервису (до 30 с) — без удержания соединения БД: всё
    # нужное прочитано, сессия закрывается (close не экспайрит объекты — `user`
    # остаётся читаемым для заголовка X-Actor-Id).
    await db.close()
    try:
        data = await service_request("GET", "/account", user, params={"account_number": number})
        status, current = _balance_fields(data)
        return {**result, "status": status, "current": current}
    except HTTPException as exc:
        if exc.status_code not in (502, 503):
            raise
        return {**result, "status": "unavailable"}


class PaymentAccountIn(BaseModel):
    account_number: str = Field(min_length=1, max_length=64)


# POST, а не GET с query: номер счёта не оседает в URL и access-логах edge
# (A10-SAT-10). До сервиса — внутренняя сеть, там прежний GET.
@router.post("/account")
@limiter.limit("60/minute")
async def account(request: Request, body: PaymentAccountIn, user: User = Depends(reader)):
    return await service_request("GET", "/account", user, params={"account_number": body.account_number})


class PaymentAccountsIn(BaseModel):
    # Зеркало потолка сервиса (payment_control.app.MAX_ACCOUNTS): отсекаем
    # перебор до сетевого похода. Импортировать оттуда нельзя — это отдельный
    # сервис в своём контейнере.
    account_numbers: list[str] = Field(min_length=1, max_length=200)


# POST, а не GET с повторяющимися параметрами: 200 номеров в URL осели бы в
# access-логах edge. Счёт без данных в ответе отсутствует — вызывающий обязан
# показать «нет данных», а не ноль.
@router.post("/accounts/balances")
@limiter.limit("60/minute")
async def account_balances(request: Request, body: PaymentAccountsIn, user: User = Depends(reader)):
    """Текущие снимки балансов сразу по нескольким лицевым счетам."""
    return await service_request("POST", "/accounts/balances", user, json=body.model_dump())


@router.get("/imports")
async def imports(offset: int = Query(0, ge=0), user: User = Depends(reader)):
    return await service_request("GET", "/imports", user, params={"offset": offset})


@router.post("/imports/preview")
@limiter.limit("10/minute")
async def preview(request: Request, kind: Literal["balances", "payments"] = Form(...),
                  as_of: date = Form(...), source: str = Form(..., min_length=1, max_length=100),
                  file: UploadFile = File(...), user: User = Depends(staff)):
    content = await file.read(MAX_BYTES + 1)
    if len(content) > MAX_BYTES:
        raise HTTPException(413, "Файл превышает 5 МБ")
    return await service_request("POST", "/imports/preview", user,
                                 data={"kind": kind, "as_of": as_of.isoformat(), "source": source},
                                 files={"file": (file.filename or "upload", content, file.content_type)})


@router.get("/imports/{batch_id}")
async def import_detail(batch_id: int, offset: int = Query(0, ge=0), user: User = Depends(reader)):
    return await service_request("GET", f"/imports/{batch_id}", user, params={"offset": offset})


@router.post("/imports/{batch_id}/activate")
@limiter.limit("30/minute")
async def activate(request: Request, batch_id: int, user: User = Depends(staff)):
    return await service_request("POST", f"/imports/{batch_id}/activate", user)


class Deactivate(BaseModel):
    reason: str = Field(min_length=3, max_length=500)


@router.post("/imports/{batch_id}/deactivate")
@limiter.limit("30/minute")
async def deactivate(request: Request, batch_id: int, body: Deactivate, user: User = Depends(staff)):
    return await service_request("POST", f"/imports/{batch_id}/deactivate", user, json=body.model_dump())
