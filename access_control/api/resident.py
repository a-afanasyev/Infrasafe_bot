"""APPLICANT-API контроля доступа: личный кабинет жителя (§6.4, §16.2).

Единый API для бота И TWA (§4 п.4-5): клиент без бизнес-логики. Аутентификация —
существующая JWT/cookie (``require_action``, НЕ device-auth). RBAC: только
роль ``applicant`` (личный кабинет жителя); прочие роли → 403, без auth → 401.

КЛЮЧЕВАЯ ГРАНИЦА (§6.4): житель видит/создаёт ТОЛЬКО для своих approved-квартир
(``user_apartments.status='approved'``). Чужой ``apartment_id``/чужой пропуск → 403.

Эндпоинты:
* ``GET  /my/vehicles``  — авто approved-квартир (vehicle_apartments active);
* ``GET  /my/passes``    — пропуска своих квартир ИЛИ созданные собой (фильтр status);
* ``GET  /my/requests``  — заявки свои ИЛИ по своим квартирам (фильтр status);
* ``GET  /my/events``    — события по своим авто/квартирам;
* ``POST /requests``     — заявка на постоянный авто (pending);
* ``POST /passes``       — временный пропуск taxi|guest|delivery (active, source=resident);
* ``POST /passes/{id}/cancel`` — отмена своего пропуска (revoked), идемпотентно.

Конверт списка единый: ``{items, total, limit, offset}``. Пагинация: ``limit``
дефолт 50, max 200; ``offset`` ≥ 0. Сортировка по времени desc. Валидация тела —
pydantic (422).
"""
from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import bindparam, text
from sqlalchemy.orm import Session

from access_control.api.registry import (
    ApartmentLink,
    PassesPage,
    PassRow,
    RequestRow,
    RequestsPage,
    VehicleRow,
    VehiclesPage,
)
from access_control.services.action_rate_limit import enforce_resident_write_limit
from access_control.services.code_rate_limit import get_failure_store
from access_control.services.device_auth import resolve_client_ip
from access_control.services.resident import (
    ApartmentNotOwned,
    DecisionNotFound,
    EntryNotOwned,
    PassNotFound,
    PassNotOwned,
    SpotAssignmentNotFound,
    SpotAssignmentNotOwned,
    ZoneNotResolved,
    RESIDENT_PASS_MAX_ENTRIES,
    RESIDENT_PASS_MAX_TTL,
    approved_apartment_ids,
    cancel_resident_pass,
    confirm_disputed_entry,
    create_resident_pass,
    create_resident_request,
    list_resident_events,
    list_resident_passes,
    list_resident_requests,
    list_resident_spot_assignments,
    list_resident_vehicles,
    toggle_resident_spot_limit,
)
from uk_management_bot.api.dependencies import require_action
from uk_management_bot.database.session import get_db

router = APIRouter(prefix="/api/v1/access", tags=["access-resident"])

# RBAC (§6.4): личный кабинет жителя — только applicant. Прочие роли → 403.

# A6-P2-50: пагинация — общая, см. api/pagination.py
from access_control.api.pagination import (  # noqa: E402
    DEFAULT_LIMIT,
    limit_query as _limit,
)

# Лимиты длины пользовательских строк (защита от чрезмерного ввода).
_PLATE_MAX_LEN = 32
_TEXT_MAX_LEN = 64

# Типы пропусков, доступные жителю (§6.4). Совпадает с RESIDENT_PASS_TYPES сервиса.
ResidentPassType = "taxi", "guest", "delivery"


# ------------------------------ тела запросов ------------------------------


class CreateResidentRequest(BaseModel):
    """Заявка жителя на постоянный авто (§6.4)."""

    apartment_id: int
    plate_number_original: str = Field(..., min_length=1, max_length=_PLATE_MAX_LEN)
    relation_type: str | None = Field(
        None, description="owner|tenant|family|service"
    )
    # Марка/модель/цвет — необязательные подсказки клиента. В пилоте у заявки нет
    # колонок под них (DATA_MODEL_PILOT фиксирует минимальную модель); атрибуты
    # авто задаёт менеджер при подтверждении (создании vehicle). Принимаются для
    # совместимости контракта клиента (бот+TWA), но не сохраняются.
    brand: str | None = Field(None, max_length=_TEXT_MAX_LEN)
    model: str | None = Field(None, max_length=_TEXT_MAX_LEN)
    color: str | None = Field(None, max_length=_TEXT_MAX_LEN)

    @model_validator(mode="after")
    def _validate(self) -> "CreateResidentRequest":
        if not self.plate_number_original.strip():
            raise ValueError("plate_number_original must be non-empty")
        if self.relation_type is not None and self.relation_type not in (
            "owner", "tenant", "family", "service"
        ):
            raise ValueError("relation_type must be owner|tenant|family|service")
        return self


class CreateResidentPass(BaseModel):
    """Временный пропуск жителем (единая модель §5.4, §6.4)."""

    apartment_id: int
    pass_type: str = Field(..., description="taxi|guest|delivery")
    valid_until: dt.datetime
    plate_number_original: str | None = Field(None, max_length=_PLATE_MAX_LEN)
    valid_from: dt.datetime | None = None
    max_entries: int = Field(1, ge=1, le=RESIDENT_PASS_MAX_ENTRIES)
    zone_id: int | None = None

    @model_validator(mode="after")
    def _validate(self) -> "CreateResidentPass":
        if self.pass_type not in ResidentPassType:
            raise ValueError(f"pass_type must be one of {ResidentPassType}")
        if self.valid_from is not None and self.valid_from > self.valid_until:
            raise ValueError("valid_from must be <= valid_until")
        until = self.valid_until if self.valid_until.tzinfo else self.valid_until.replace(tzinfo=dt.timezone.utc)
        if until > dt.datetime.now(dt.timezone.utc) + RESIDENT_PASS_MAX_TTL:
            raise ValueError(f"valid_until must be within {RESIDENT_PASS_MAX_TTL.days} days")
        return self


class CancelResponse(BaseModel):
    ok: bool
    pass_id: int
    status: str
    replayed: bool


class ConfirmEntryRequest(BaseModel):
    """Ответ жителя на спорный въезд (§6.4, §9.4): confirm|deny."""

    response: str = Field(..., description="confirm|deny")

    @model_validator(mode="after")
    def _validate(self) -> "ConfirmEntryRequest":
        if self.response not in ("confirm", "deny"):
            raise ValueError("response must be confirm|deny")
        return self


class ConfirmEntryResponse(BaseModel):
    """Подтверждение зафиксировано (совещательно: шлагбаум НЕ открыт)."""

    ok: bool
    decision_id: int
    response: str
    created_at: dt.datetime


class CreatePassResponse(PassRow):
    """Ответ создания пропуска: поля пропуска + PLAINTEXT одноразовый код (§9.3).

    ``one_time_code`` присутствует РОВНО ОДИН раз — только для гостевого пропуска
    без номера (житель передаёт код гостю). В списках (``GET /my/passes``) код
    НЕ возвращается (там ``PassRow`` без этого поля).
    """

    one_time_code: str | None = None


# ------------------------------ DTO событий ------------------------------


class ResidentEventRow(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: int
    event_id: str
    occurred_at: dt.datetime
    direction: str
    gate_id: int | None
    zone_id: int | None
    apartment_id: int | None
    plate_number_normalized: str | None
    decision: str | None
    reason: str | None


class ResidentEventsPage(BaseModel):
    model_config = ConfigDict(frozen=True)

    items: list[ResidentEventRow]
    total: int
    limit: int
    offset: int


# ------------------------------ DTO «Моё место» ------------------------------


class SpotAssignmentRow(BaseModel):
    """Закрепление места квартиры жителя (§6.4, «Моё место»)."""

    model_config = ConfigDict(frozen=True)

    id: int
    spot_id: int
    spot_code: str
    zone_id: int
    zone_code: str
    zone_name: str
    apartment_id: int
    ownership_type: str
    valid_from: dt.datetime | None
    valid_until: dt.datetime | None
    status: str
    enforce_limit: bool
    # Занятость (§10.3, «занято X из Y»).
    occupied: int
    spots: int


class SpotAssignmentsPage(BaseModel):
    model_config = ConfigDict(frozen=True)

    items: list[SpotAssignmentRow]
    total: int


class ToggleLimitRequest(BaseModel):
    """Тело переключения тумблера лимита места (§6.4): on/off."""

    enabled: bool


class ToggleLimitResponse(BaseModel):
    ok: bool
    assignment_id: int
    enforce_limit: bool
    replayed: bool


# ------------------------------ READ: /my/vehicles ------------------------------


def _owned_apartment_links(db: Session, vehicle_ids: list[int],
                           apartment_ids: list[int]) -> dict[int, list[ApartmentLink]]:
    """Связи vehicle_apartments, ограниченные approved-квартирами пользователя (§6.4).

    Возвращаются ТОЛЬКО связи со «своими» квартирами — чужие привязки авто наружу
    не отдаются.
    """
    if not vehicle_ids:
        return {}
    stmt = text(
        "SELECT vehicle_id, apartment_id, relation_type, status, valid_from, "
        " valid_until, approved_by_user_id, approved_at "
        "FROM vehicle_apartments "
        "WHERE vehicle_id IN :vids AND apartment_id IN :apts ORDER BY id"
    ).bindparams(
        bindparam("vids", expanding=True), bindparam("apts", expanding=True)
    )
    out: dict[int, list[ApartmentLink]] = {vid: [] for vid in vehicle_ids}
    for r in db.execute(stmt, {"vids": vehicle_ids, "apts": apartment_ids}).mappings():
        out[r["vehicle_id"]].append(
            ApartmentLink(
                apartment_id=r["apartment_id"],
                relation_type=r["relation_type"],
                status=r["status"],
                valid_from=r["valid_from"],
                valid_until=r["valid_until"],
                approved_by_user_id=r["approved_by_user_id"],
                approved_at=r["approved_at"],
            )
        )
    return out


@router.get("/my/vehicles", response_model=VehiclesPage)
def my_vehicles(
    limit: int = _limit(DEFAULT_LIMIT),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    user=Depends(require_action("access.resident.self")),
) -> VehiclesPage:
    """Авто, активно привязанные к approved-квартирам жителя (§6.4)."""
    rows, total = list_resident_vehicles(db, user_id=user.id, limit=limit, offset=offset)
    if not rows:
        return VehiclesPage(items=[], total=total, limit=limit, offset=offset)
    apts = approved_apartment_ids(db, user.id)
    links = _owned_apartment_links(db, [r["id"] for r in rows], apts)
    items = [
        VehicleRow(
            id=r["id"],
            plate_number_original=r["plate_number_original"],
            plate_number_normalized=r["plate_number_normalized"],
            plate_country=r["plate_country"],
            plate_type=r["plate_type"],
            brand=r["make"],
            model=r["model"],
            color=r["color"],
            vehicle_class=r["vehicle_class"],
            status=r["status"],
            blocked_reason=r["blocked_reason"],
            blocked_by_user_id=r["blocked_by_user_id"],
            blocked_at=r["blocked_at"],
            apartments=links.get(r["id"], []),
        )
        for r in rows
    ]
    return VehiclesPage(items=items, total=total, limit=limit, offset=offset)


# ------------------------------ READ: /my/passes ------------------------------


@router.get("/my/passes", response_model=PassesPage)
def my_passes(
    status_: str | None = Query(None, alias="status"),
    limit: int = _limit(DEFAULT_LIMIT),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    user=Depends(require_action("access.resident.self")),
) -> PassesPage:
    """Пропуска квартир жителя ИЛИ созданные им самим (§6.4). Фильтр ``status``."""
    rows, total = list_resident_passes(
        db, user_id=user.id, status=status_, limit=limit, offset=offset
    )
    items = [PassRow(**r) for r in rows]
    return PassesPage(items=items, total=total, limit=limit, offset=offset)


# ------------------------------ READ: /my/requests ------------------------------


@router.get("/my/requests", response_model=RequestsPage)
def my_requests(
    status_: str | None = Query(None, alias="status"),
    limit: int = _limit(DEFAULT_LIMIT),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    user=Depends(require_action("access.resident.self")),
) -> RequestsPage:
    """Заявки жителя на постоянный авто: созданные им ИЛИ по его квартирам (§6.4)."""
    rows, total = list_resident_requests(
        db, user_id=user.id, status=status_, limit=limit, offset=offset
    )
    items = [RequestRow(**r) for r in rows]
    return RequestsPage(items=items, total=total, limit=limit, offset=offset)


# ------------------------------ READ: /my/events ------------------------------


@router.get("/my/events", response_model=ResidentEventsPage)
def my_events(
    limit: int = _limit(DEFAULT_LIMIT),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    user=Depends(require_action("access.resident.self")),
) -> ResidentEventsPage:
    """События проезда по авто/квартирам жителя (§6.4: только свои события).

    Сопоставление: ``apartment_id`` ∈ approved-квартиры жителя ИЛИ
    ``plate_number_normalized`` ∈ номера авто его квартир (покрывает и постоянный
    авто, и taxi-pass, где apartment_id у события может отсутствовать).
    """
    rows, total = list_resident_events(db, user_id=user.id, limit=limit, offset=offset)
    items = [ResidentEventRow(**r) for r in rows]
    return ResidentEventsPage(items=items, total=total, limit=limit, offset=offset)


# ------------------------------ READ: /my/spots ------------------------------


@router.get("/my/spots", response_model=SpotAssignmentsPage)
def my_spots(
    db: Session = Depends(get_db),
    user=Depends(require_action("access.resident.self")),
) -> SpotAssignmentsPage:
    """Закрепления парковочных мест квартир жителя (§6.4, «Моё место»).

    Отдаёт код места, зону, тип владения, срок, ``enforce_limit`` и занятость
    (``occupied``/``spots`` — «занято X из Y»). Только свои квартиры (§6.4).
    """
    rows = list_resident_spot_assignments(db, user_id=user.id)
    items = [SpotAssignmentRow(**r) for r in rows]
    return SpotAssignmentsPage(items=items, total=len(items))


# ------------------------------ WRITE: /my/spot-assignments/{id}/toggle-limit ------------------------------


@router.post(
    "/my/spot-assignments/{assignment_id}/toggle-limit",
    response_model=ToggleLimitResponse,
)
def post_toggle_spot_limit(
    body: ToggleLimitRequest,
    request: Request,
    assignment_id: int = Path(..., description="parking_spot_assignments.id"),
    db: Session = Depends(get_db),
    user=Depends(require_action("access.resident.self")),
) -> ToggleLimitResponse:
    """Включить/выключить лимит места на СВОЁМ закреплении (§6.4, §10.3).

    Сценарий «2-я машина на 10 минут»: ``enabled=False`` снимает лимит (авто сверх
    числа мест пускают), ``enabled=True`` возвращает. Идемпотентно. 404 если
    закрепления нет; 403 если квартира не своя.
    """
    try:
        outcome = toggle_resident_spot_limit(
            db,
            actor_user_id=user.id,
            assignment_id=assignment_id,
            enabled=body.enabled,
            ip_address=resolve_client_ip(request),
        )
    except SpotAssignmentNotFound:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="spot assignment not found"
        )
    except SpotAssignmentNotOwned:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="spot assignment not owned"
        )
    return ToggleLimitResponse(
        ok=True,
        assignment_id=outcome.assignment_id,
        enforce_limit=outcome.enforce_limit,
        replayed=outcome.replayed,
    )


# ------------------------------ WRITE: /requests ------------------------------


@router.post("/requests", response_model=RequestRow, status_code=status.HTTP_201_CREATED)
def post_request(
    body: CreateResidentRequest,
    request: Request,
    db: Session = Depends(get_db),
    user=Depends(require_action("access.resident.self")),
) -> RequestRow:
    """Создать заявку на постоянный авто (§6.4). 403 если квартира не своя.

    AUD8-SEC-02: per-user лимит попыток в окне → 429 (флуд очереди менеджера).
    """
    enforce_resident_write_limit(get_failure_store(), user_id=user.id, action="request")
    try:
        req = create_resident_request(
            db,
            actor_user_id=user.id,
            apartment_id=body.apartment_id,
            plate_number_original=body.plate_number_original,
            relation_type=body.relation_type,
            ip_address=resolve_client_ip(request),
        )
    except ApartmentNotOwned as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    return RequestRow(
        id=req.id,
        apartment_id=req.apartment_id,
        created_by_user_id=req.created_by_user_id,
        vehicle_id=req.vehicle_id,
        plate_number_original=req.plate_number_original,
        plate_number_normalized=req.plate_number_normalized,
        relation_type=req.relation_type,
        status=req.status,
        reviewed_by_user_id=req.reviewed_by_user_id,
        reviewed_at=req.reviewed_at,
        review_comment=req.review_comment,
        created_at=req.created_at,
    )


# ------------------------------ WRITE: /passes ------------------------------


@router.post(
    "/passes", response_model=CreatePassResponse, status_code=status.HTTP_201_CREATED
)
def post_pass(
    body: CreateResidentPass,
    request: Request,
    db: Session = Depends(get_db),
    user=Depends(require_action("access.resident.self")),
) -> CreatePassResponse:
    """Создать временный пропуск (§6.4). 403 если квартира не своя; 422 если зона
    не определена однозначно (нужен ``zone_id``).

    §9.3: гостевой пропуск без номера → в ответе РОВНО ОДИН раз возвращается
    PLAINTEXT одноразовый код (``one_time_code``); далее он недоступен (в БД хэш).

    AUD8-SEC-02: per-user лимит попыток в окне → 429 (флуд гостевых кодов).
    """
    enforce_resident_write_limit(get_failure_store(), user_id=user.id, action="pass")
    try:
        created = create_resident_pass(
            db,
            actor_user_id=user.id,
            apartment_id=body.apartment_id,
            pass_type=body.pass_type,
            valid_until=body.valid_until,
            plate_number_original=body.plate_number_original,
            valid_from=body.valid_from,
            max_entries=body.max_entries,
            zone_id=body.zone_id,
            ip_address=resolve_client_ip(request),
        )
    except ApartmentNotOwned as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except ZoneNotResolved as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"error": "zone_not_resolved", "message": str(exc)},
        )
    ap = created.access_pass
    return CreatePassResponse(
        id=ap.id,
        pass_type=ap.pass_type,
        apartment_id=ap.apartment_id,
        created_by_user_id=ap.created_by_user_id,
        zone_id=ap.zone_id,
        plate_number_original=ap.plate_number_original,
        plate_number_normalized=ap.plate_number_normalized,
        valid_from=ap.valid_from,
        valid_until=ap.valid_until,
        max_entries=ap.max_entries,
        used_entries=ap.used_entries,
        status=ap.status,
        source=ap.source,
        created_at=ap.created_at,
        one_time_code=created.one_time_code,
    )


@router.post("/passes/{pass_id}/cancel", response_model=CancelResponse)
def post_cancel_pass(
    request: Request,
    pass_id: int = Path(..., description="access_passes.id"),
    db: Session = Depends(get_db),
    user=Depends(require_action("access.resident.self")),
) -> CancelResponse:
    """Отменить свой пропуск → ``revoked`` (§6.4). Идемпотентно. 404/403 для чужого."""
    try:
        outcome = cancel_resident_pass(
            db,
            actor_user_id=user.id,
            pass_id=pass_id,
            ip_address=resolve_client_ip(request),
        )
    except PassNotFound:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="pass not found"
        )
    except PassNotOwned:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="pass not owned"
        )
    return CancelResponse(
        ok=True,
        pass_id=outcome.pass_id,
        status=outcome.status,
        replayed=outcome.replayed,
    )


# ------------------------------ WRITE: /my/entries/{id}/confirm ------------------------------


@router.post(
    "/my/entries/{decision_id}/confirm", response_model=ConfirmEntryResponse
)
def post_confirm_entry(
    body: ConfirmEntryRequest,
    request: Request,
    decision_id: int = Path(..., description="access_decisions.id (спорный въезд)"),
    db: Session = Depends(get_db),
    user=Depends(require_action("access.resident.self")),
) -> ConfirmEntryResponse:
    """Подтвердить/опровергнуть спорный въезд (§6.4, §9.4). Идемпотентно (upsert).

    СОВЕЩАТЕЛЬНО: ответ фиксируется и показывается оператору, но решение НЕ
    меняется и шлагбаум НЕ открывается — финальное решение за оператором (§9.5).
    404 если решения нет; 403 если въезд не относится к авто approved-квартиры
    пользователя.
    """
    try:
        outcome = confirm_disputed_entry(
            db,
            actor_user_id=user.id,
            decision_id=decision_id,
            response=body.response,
            ip_address=resolve_client_ip(request),
        )
    except DecisionNotFound:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="decision not found"
        )
    except EntryNotOwned:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="entry not owned"
        )
    return ConfirmEntryResponse(
        ok=True,
        decision_id=outcome.decision_id,
        response=outcome.response,
        created_at=outcome.created_at,
    )
