from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession
from uk_management_bot.api.dependencies import get_db, get_current_user, require_action
from uk_management_bot.api.rate_limit import limiter
from uk_management_bot.utils.auth_helpers import get_user_roles
from uk_management_bot.authz import ACTIONS, actions_for_roles, is_superadmin
from uk_management_bot.authz.catalog import is_menu_mode
from uk_management_bot.api.profile import service
from uk_management_bot.database.models.user import User
from pydantic import BaseModel, EmailStr
from typing import Optional

router = APIRouter()

# uz — латиница, uz_cyrl — узбекская кириллица (простой режим исполнителя).
ALLOWED_LANGUAGES = {"ru", "uz", "uz_cyrl"}


class ProfileOut(BaseModel):
    id: int
    telegram_id: int
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None
    language: str = "ru"
    status: str = "pending"
    verification_status: str = "pending"
    roles: Optional[list[str]] = None
    active_role: Optional[str] = None
    # AUD3-16: lets the SPA decide whether the "current password" field is
    # required when changing the password (true) vs first-time set (false).
    has_password: bool = False
    # Простой режим исполнителя: TWA показывает упрощённый интерфейс. Включает
    # менеджер (PATCH /shifts/employees/{id}/simple-mode), сам пользователь — нет.
    simple_mode: bool = False
    # RBAC A1: действия, которые дают роли пользователя (authz/catalog.py). Это
    # ПОДСКАЗКА интерфейсу — какие разделы и кнопки показывать; статус аккаунта
    # здесь не учитывается, как не учитывался при гейтинге по ролям. Решение
    # принимает сервер на каждом запросе (require_action).
    actions: list[str] = []
    # Суперадмин из ADMIN_USER_IDS: может менять роли и права в админке ролей.
    is_superadmin: bool = False
    model_config = {"from_attributes": True}

    @classmethod
    def from_user(cls, user: User) -> "ProfileOut":
        roles_list = get_user_roles(user)
        actions = set(actions_for_roles(roles_list))
        superadmin = is_superadmin(user)
        if superadmin:
            actions |= {key for key, action in ACTIONS.items() if action.superadmin_bypass}
        return cls(
            actions=sorted(actions),
            is_superadmin=superadmin,
            id=user.id,
            telegram_id=user.telegram_id,
            first_name=user.first_name,
            last_name=user.last_name,
            phone=user.phone,
            email=user.email,
            language=user.language,
            status=user.status,
            verification_status=getattr(user, "verification_status", "pending"),
            roles=roles_list,
            active_role=getattr(user, "active_role", None),
            has_password=bool(getattr(user, "password_hash", None)),
            simple_mode=getattr(user, "simple_mode", False) is True,
        )


class UpdateProfileBody(BaseModel):
    language: Optional[str] = None
    # SEC-05: полноценная RFC-валидация вместо `"@" not in email`.
    email: Optional[EmailStr] = None


@router.get("", response_model=ProfileOut)
async def get_profile(user: User = Depends(get_current_user)):
    return ProfileOut.from_user(user)


@router.patch("")
# A10-API-03: email — логин парольного входа; без лимита и с 500 на дубле
# ручка была оракулом существования адреса.
@limiter.limit("10/minute")
async def update_profile(
    request: Request,
    body: UpdateProfileBody,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if body.language is not None and body.language not in ALLOWED_LANGUAGES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"language must be one of: {sorted(ALLOWED_LANGUAGES)}",
        )
    try:
        await service.apply_profile_update(
            db,
            user.id,
            language=body.language,
            # Валидация формата — pydantic EmailStr (422 на невалидном).
            email=str(body.email) if body.email is not None else None,
        )
    except service.EmailTakenError:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Email is already in use")
    return {"ok": True}


# DEAD-07 (PR-11): POST /profile/documents удалён — 0 вызовов (фронт grep,
# прод-access-логи api за всю историю), TODO-заглушка без интеграции с
# MediaService; документы загружаются бот-флоу (handlers/onboarding).


# ── Role switch ──────────────────────────────────────────


class RoleSwitchBody(BaseModel):
    active_role: str


class RoleSwitchOut(BaseModel):
    active_role: str
    roles: list[str]


# A12-P3-01: смена режима меню пишет в БД и рассылает обновление — без лимита.
ROLE_SWITCH_RATE_LIMIT = "20/minute"


@router.patch("/role", response_model=RoleSwitchOut)
@limiter.limit(ROLE_SWITCH_RATE_LIMIT)
async def switch_role(
    request: Request,
    body: RoleSwitchBody,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Switch user's active role. Role must be in user's roles list."""
    roles = get_user_roles(user)
    if body.active_role not in roles:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Role '{body.active_role}' not in user roles: {roles}",
        )
    if not is_menu_mode(body.active_role):
        # Капабилити (контролёр показаний, инженер) и свои роли — не режим меню.
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Role is not a switchable mode",
        )
    await service.set_active_role(db, user.id, active_role=body.active_role)
    return RoleSwitchOut(active_role=body.active_role, roles=roles)


# ── User apartments (TWA) ────────────────────────────────


@router.get("/apartments")
async def get_my_apartments(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Get apartments linked to current user (approved only)."""
    rows = await service.approved_apartment_rows(db, user.id)
    return [
        {
            "apartment_id": apt.id,
            "apartment_number": apt.apartment_number,
            "building_address": bld_addr,
            "yard_name": yard_name,
            "full_address": f"Квартира {apt.apartment_number}, {bld_addr}, ({yard_name})",  # html-raw: JSON-ответ API, не Telegram
        }
        for apt, bld_addr, yard_name in rows
    ]


class RequestAddressYard(BaseModel):
    id: int
    label: str


class RequestAddressBuilding(BaseModel):
    id: int
    label: str
    yard_id: int


class RequestAddressApartment(BaseModel):
    id: int
    label: str
    building_id: int
    yard_id: int


class RequestAddressesOut(BaseModel):
    yards: list[RequestAddressYard]
    buildings: list[RequestAddressBuilding]
    apartments: list[RequestAddressApartment]
    # Подземные паркинги дворов жителя: id — это id двора, уровень адреса — "parking".
    parkings: list[RequestAddressYard] = []


@router.get("/request-addresses", response_model=RequestAddressesOut)
async def get_request_addresses(
    user: User = Depends(require_action("requests.create")),
    db: AsyncSession = Depends(get_db),
):
    """Три набора доступных жителю уровней адреса для создания заявки.

    Множественные наборы (из ВСЕХ approved-квартир + UserYard, только активная
    цепочка). yard_id/building_id обязательны (каскад в UI). Единый источник
    правил — resolve_request_address.list_available_request_addresses_async.
    """
    from uk_management_bot.services.request_address import (
        list_available_request_addresses_async,
    )

    return await list_available_request_addresses_async(db, user.id)
