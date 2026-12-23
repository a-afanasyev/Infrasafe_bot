"""WRITE-операции жителя над общей базой access_control (§6.4, §16.2).

Личный кабинет жителя: заявка на постоянный авто, временный пропуск, отмена
своего пропуска. Это тот же единый API и та же общая база (§4 п.4-5), которой
пользуются И бот, И TWA — клиент без бизнес-логики.

КЛЮЧЕВАЯ ГРАНИЦА БЕЗОПАСНОСТИ (§6.4): житель создаёт/отменяет ТОЛЬКО для своих
``approved``-квартир (``user_apartments.status='approved'``). Любой чужой
``apartment_id``/чужой пропуск → ``ApartmentNotOwned``/``PassNotOwned`` (403 на
границе API). Связь со статусом ``pending`` владения НЕ даёт.

Инварианты:
* номер нормализуется через ``services.normalization`` (§12);
* заявка создаётся как ``pending`` — постоянный авто активируется только после
  подтверждения УК (§4 п.7, review делает менеджер);
* пропуск создаётся как ``active`` c ``source='resident'`` (единая модель §5.4);
* зона пропуска: если не задана явно — резолвится по обслуживающим квартиру зонам
  (apartment→building→yard ∈ ``parking_zone_yards``); одна → берётся, несколько/
  ноль → ``ZoneNotResolved`` (422), требуется явный ``zone_id``;
* каждое изменение пишет append-only ``access_audit_logs`` с hash-chain (§9.7),
  без ПД в логах (§11);
* отмена идемпотентна: повторная отмена revoked-пропуска возвращает результат без
  второй аудит-строки.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from sqlalchemy import bindparam, text
from sqlalchemy.orm import Session

from access_control.domain.enums import (
    EntryConfirmationResponse,
    PassStatus,
    PassType,
    ResidentRequestStatus,
)
from access_control.domain.events import AccessDecision
from access_control.domain.parking import ParkingSpotAssignment
from access_control.domain.passes import AccessPass, ResidentAccessRequest
from access_control.services.management import write_audit
from access_control.services.parking_occupancy import apartment_spot_occupancy
from access_control.services.normalization import normalize_plate
from access_control.services.one_time_codes import generate_code, hash_code
# AUD6-P2-41: канон вместо локальной копии (15 идентичных def _utcnow по
# репо — ровно тот класс дрейфа, что уже стрелял tz-багами, AUD5-CODE-3).
from uk_management_bot.utils.datetime_utils import utc_now as _utcnow

# TTL одноразового гостевого кода (§9.3): не более 30 минут.
GUEST_CODE_MAX_TTL = dt.timedelta(minutes=30)

# Потолки пропуска, который житель выписывает сам: дольше и чаще — постоянный авто
# через подтверждение УК.
RESIDENT_PASS_MAX_TTL = dt.timedelta(days=30)
RESIDENT_PASS_MAX_ENTRIES = 10

# Типы пропусков, которые житель вправе создавать самостоятельно (§6.4). Полный
# enum (courier/service/contractor/emergency) — служебные, создаются УК/системой.
RESIDENT_PASS_TYPES = ("taxi", "guest", "delivery")


# --------------------------- исключения/DTO ---------------------------


class ApartmentNotOwned(Exception):
    """Квартира не принадлежит пользователю как approved (403)."""


class ZoneNotResolved(Exception):
    """Зона пропуска не определена однозначно — нужен явный ``zone_id`` (422)."""


class PassNotFound(Exception):
    """Пропуск не найден (404)."""


class PassNotOwned(Exception):
    """Пропуск принадлежит чужой квартире/создан другим пользователем (403)."""


class DecisionNotFound(Exception):
    """Решение спорного въезда не найдено (404)."""


class EntryNotOwned(Exception):
    """Спорный въезд не относится к авто approved-квартиры пользователя (403)."""


class SpotAssignmentNotFound(Exception):
    """Закрепление парковочного места не найдено (404)."""


class SpotAssignmentNotOwned(Exception):
    """Закрепление относится к чужой квартире (403)."""


@dataclass(frozen=True)
class ResidentPassCreated:
    """Результат создания пропуска: сам пропуск + PLAINTEXT одноразовый код (§9.3).

    ``one_time_code`` НЕ None только для гостевого пропуска без номера — это
    единственный момент, когда житель видит код (чтобы передать гостю). Код
    нигде не сохраняется в открытом виде (в БД только HMAC-хэш) и НЕ логируется.
    """

    access_pass: AccessPass
    one_time_code: str | None


@dataclass(frozen=True)
class CancelOutcome:
    """Результат отмены пропуска: финальный статус + признак повтора."""

    pass_id: int
    status: str
    replayed: bool


@dataclass(frozen=True)
class EntryConfirmationOutcome:
    """Результат подтверждения спорного въезда жителем (совещательный сигнал §9.4)."""

    decision_id: int
    response: str
    created_at: dt.datetime


@dataclass(frozen=True)
class SpotLimitToggleOutcome:
    """Результат переключения тумблера лимита места (§6.4, §10.3)."""

    assignment_id: int
    enforce_limit: bool
    replayed: bool




def _cap_guest_ttl(valid_until: dt.datetime | None) -> dt.datetime:
    """Ужать срок гостевого кода до ≤ now+30мин (§9.3). Возвращает aware-datetime.

    Запрошенный ``valid_until`` (naive трактуется как UTC) не может превышать
    ``now + 30 минут``; None или больший срок → cap.
    """
    now = _utcnow()
    cap = now + GUEST_CODE_MAX_TTL
    vu = valid_until
    if vu is not None and vu.tzinfo is None:
        vu = vu.replace(tzinfo=dt.timezone.utc)
    if vu is None or vu > cap:
        return cap
    return vu


# --------------------------- владение (§6.4) ---------------------------


def approved_apartment_ids(db: Session, user_id: int) -> list[int]:
    """``apartment_id`` всех approved-квартир пользователя (граница владения §6.4)."""
    rows = db.execute(
        text(
            "SELECT apartment_id FROM user_apartments "
            "WHERE user_id = :u AND status = 'approved'"
        ),
        {"u": user_id},
    ).scalars()
    return list(rows)


def _ensure_owns_apartment(db: Session, user_id: int, apartment_id: int) -> None:
    if apartment_id not in approved_apartment_ids(db, user_id):
        raise ApartmentNotOwned(
            f"apartment {apartment_id} is not an approved apartment of user {user_id}"
        )


def _serving_zone_ids(db: Session, apartment_id: int) -> list[int]:
    """Зоны, обслуживающие квартиру: apartment→building→yard ∈ parking_zone_yards."""
    rows = db.execute(
        text(
            "SELECT DISTINCT pzy.zone_id "
            "FROM apartments a "
            "JOIN buildings b ON b.id = a.building_id "
            "JOIN parking_zone_yards pzy ON pzy.yard_id = b.yard_id "
            "WHERE a.id = :a"
        ),
        {"a": apartment_id},
    ).scalars()
    return list(rows)


def _resolve_zone_id(db: Session, apartment_id: int, zone_id: int | None) -> int:
    """Определить зону пропуска (§ зоно-резолв). Явный zone_id — только из обслуживающих
    квартиру: иначе житель выписал бы себе въезд в чужую зону (``ZoneNotResolved``, 422).

    Без zone_id — дефолт по адресу жителя: первая (минимальный id) обслуживающая зона
    квартиры. Если адресу не сопоставлена ни одна зона — ``ZoneNotResolved`` (422).
    """
    serving = sorted(_serving_zone_ids(db, apartment_id))
    if zone_id is not None:
        if zone_id not in serving:
            raise ZoneNotResolved("zone_id does not serve this apartment")
        return zone_id
    if serving:
        return serving[0]
    raise ZoneNotResolved(
        "zone_id is required: no parking zone serves this apartment"
    )


# --------------------------- публичные операции ---------------------------


def create_resident_request(
    db: Session,
    *,
    actor_user_id: int,
    apartment_id: int,
    plate_number_original: str,
    relation_type: str | None = None,
    ip_address: str | None = None,
) -> ResidentAccessRequest:
    """Создать заявку жителя на постоянный авто (§6.4, §4 п.7).

    Проверяет владение квартирой (approved), нормализует номер (§12), создаёт
    ``pending``-заявку с ``created_by_user_id=actor``. Подтверждает заявку менеджер
    через существующий ``/requests/{id}/review`` (он же задаёт марку/модель авто).
    Аудит ``access.resident_request_create`` (PD-safe).
    """
    _ensure_owns_apartment(db, actor_user_id, apartment_id)
    plate = normalize_plate(plate_number_original)
    req = ResidentAccessRequest(
        apartment_id=apartment_id,
        created_by_user_id=actor_user_id,
        plate_number_original=plate_number_original,
        plate_number_normalized=plate.normalized,
        relation_type=relation_type,
        status=ResidentRequestStatus.PENDING.value,
    )
    db.add(req)
    db.flush()
    write_audit(
        db,
        actor_user_id=actor_user_id,
        action="access.resident_request_create",
        entity_type="resident_access_request",
        entity_id=req.id,
        details={"apartment_id": apartment_id, "relation_type": relation_type},
        ip_address=ip_address,
    )
    db.commit()
    db.refresh(req)
    return req


def create_resident_pass(
    db: Session,
    *,
    actor_user_id: int,
    apartment_id: int,
    pass_type: str,
    valid_until: dt.datetime,
    plate_number_original: str | None = None,
    valid_from: dt.datetime | None = None,
    max_entries: int = 1,
    zone_id: int | None = None,
    ip_address: str | None = None,
) -> ResidentPassCreated:
    """Создать временный пропуск жителем (единая модель §5.4, §6.4, §9.3).

    Проверяет владение квартирой, резолвит зону (явный ``zone_id`` или единственная
    обслуживающая зона), нормализует номер (если задан), создаёт ``active``-пропуск
    c ``source='resident'``, ``used_entries=0``. Аудит ``access.resident_pass_create``.

    Гостевой пропуск БЕЗ номера (§9.3): генерируется криптостойкий 8-значный
    одноразовый код, в БД сохраняется ТОЛЬКО его HMAC-хэш, TTL ужимается до ≤30 мин,
    ``max_entries=1`` (одноразовый). PLAINTEXT-код возвращается РОВНО ОДИН раз в
    ``ResidentPassCreated.one_time_code`` (житель передаёт его гостю) и НЕ логируется.
    Остальные пути (taxi/delivery, guest-с-номером) — прежняя логика по номеру.
    """
    _ensure_owns_apartment(db, actor_user_id, apartment_id)
    resolved_zone = _resolve_zone_id(db, apartment_id, zone_id)
    normalized = None
    if plate_number_original:
        normalized = normalize_plate(plate_number_original).normalized

    # §9.3: гостевой пропуск без номера → одноразовый код вместо номера.
    one_time_code: str | None = None
    one_time_code_hash: str | None = None
    if pass_type == PassType.GUEST.value and not plate_number_original:
        one_time_code = generate_code()
        one_time_code_hash = hash_code(one_time_code)
        valid_until = _cap_guest_ttl(valid_until)
        max_entries = 1  # одноразовый код

    ap = AccessPass(
        apartment_id=apartment_id,
        created_by_user_id=actor_user_id,
        pass_type=pass_type,
        zone_id=resolved_zone,
        plate_number_original=plate_number_original,
        plate_number_normalized=normalized,
        valid_from=valid_from,
        valid_until=valid_until,
        max_entries=max_entries,
        used_entries=0,
        status=PassStatus.ACTIVE.value,
        one_time_code_hash=one_time_code_hash,
        source="resident",
    )
    db.add(ap)
    db.flush()
    write_audit(
        db,
        actor_user_id=actor_user_id,
        action="access.resident_pass_create",
        entity_type="access_pass",
        entity_id=ap.id,
        # PD-safe (§11): код НЕ пишем в аудит, только признак его наличия.
        details={"apartment_id": apartment_id, "zone_id": resolved_zone,
                 "pass_type": pass_type, "max_entries": max_entries,
                 "one_time_code": one_time_code is not None},
        ip_address=ip_address,
    )
    db.commit()
    db.refresh(ap)
    return ResidentPassCreated(access_pass=ap, one_time_code=one_time_code)


def _owns_pass(db: Session, user_id: int, ap: AccessPass) -> bool:
    """Принадлежит ли пропуск пользователю: создан им ИЛИ по его approved-квартире."""
    if ap.created_by_user_id == user_id:
        return True
    return ap.apartment_id in approved_apartment_ids(db, user_id)


def cancel_resident_pass(
    db: Session,
    *,
    actor_user_id: int,
    pass_id: int,
    ip_address: str | None = None,
) -> CancelOutcome:
    """Отменить свой пропуск → ``revoked`` (§6.4). Идемпотентно.

    404 если пропуска нет; 403 (``PassNotOwned``) если чужой. Повторная отмена
    revoked-пропуска возвращает результат без второй аудит-строки (``replayed``).
    Аудит ``access.resident_pass_cancel``.
    """
    ap = db.get(AccessPass, pass_id)
    if ap is None:
        raise PassNotFound(f"pass {pass_id} not found")
    if not _owns_pass(db, actor_user_id, ap):
        raise PassNotOwned(f"pass {pass_id} does not belong to user {actor_user_id}")

    if ap.status == PassStatus.REVOKED.value:
        return CancelOutcome(pass_id=ap.id, status=ap.status, replayed=True)

    ap.status = PassStatus.REVOKED.value
    db.flush()
    write_audit(
        db,
        actor_user_id=actor_user_id,
        action="access.resident_pass_cancel",
        entity_type="access_pass",
        entity_id=ap.id,
        details={"apartment_id": ap.apartment_id},
        ip_address=ip_address,
    )
    db.commit()
    db.refresh(ap)
    return CancelOutcome(pass_id=ap.id, status=ap.status, replayed=False)


# --------------------------- спорный въезд (§6.4, §9.4) ---------------------------


def disputed_entry_recipient_ids(db: Session, normalized: str) -> list[int]:
    """user_id жителей approved-квартир, к которым active-связью привязан авто с номером.

    Адресаты уведомления о спорном въезде (§9.4): житель квартиры, к которой
    относится авто с этим нормализованным номером (vehicle active, не archived;
    vehicle_apartments active; user_apartments approved). Пусто — адресата нет.
    """
    if not normalized:
        return []
    rows = db.execute(
        text(
            "SELECT DISTINCT ua.user_id "
            "FROM vehicles v "
            "JOIN vehicle_apartments va ON va.vehicle_id = v.id AND va.status = 'active' "
            "JOIN user_apartments ua ON ua.apartment_id = va.apartment_id "
            "  AND ua.status = 'approved' "
            "WHERE v.plate_number_normalized = :norm AND v.status <> 'archived'"
        ),
        {"norm": normalized},
    ).scalars()
    return list(rows)


def _owned_apartment_for_plate(
    db: Session, *, user_id: int, normalized: str
) -> int | None:
    """apartment_id approved-квартиры пользователя с active-авто по номеру (или None).

    Граница владения для подтверждения спорного въезда (§6.4): пользователь вправе
    отвечать, только если номер относится к авто его approved-квартиры. ``None`` —
    не его авто (→ 403 на границе API).
    """
    if not normalized:
        return None
    return db.execute(
        text(
            "SELECT va.apartment_id "
            "FROM vehicles v "
            "JOIN vehicle_apartments va ON va.vehicle_id = v.id AND va.status = 'active' "
            "JOIN user_apartments ua ON ua.apartment_id = va.apartment_id "
            "  AND ua.status = 'approved' "
            "WHERE v.plate_number_normalized = :norm AND v.status <> 'archived' "
            "  AND ua.user_id = :uid LIMIT 1"
        ),
        {"norm": normalized, "uid": user_id},
    ).scalar()


def confirm_disputed_entry(
    db: Session,
    *,
    actor_user_id: int,
    decision_id: int,
    response: str,
    ip_address: str | None = None,
) -> EntryConfirmationOutcome:
    """Зафиксировать ответ жителя на спорный въезд (§6.4, §9.4, §16.2). Идемпотентно.

    СОВЕЩАТЕЛЬНО (решение CTO): запись фиксируется и показывается оператору, но
    решение НЕ меняется и шлагбаум НЕ открывается — финальное решение за оператором
    (§9.5). Граница владения (§6.4): номер спорного решения должен относиться к
    авто approved-квартиры пользователя, иначе ``EntryNotOwned`` (403). Повтор →
    upsert «последнего ответа» по ``UNIQUE(decision_id, user_id)``. Аудит
    ``access.disputed_entry_response`` без полного номера (§11).
    """
    if response not in (
        EntryConfirmationResponse.CONFIRM.value,
        EntryConfirmationResponse.DENY.value,
    ):
        raise ValueError(f"response must be confirm|deny, got {response!r}")

    decision = db.get(AccessDecision, decision_id)
    if decision is None:
        raise DecisionNotFound(f"decision {decision_id} not found")

    normalized = db.execute(
        text("SELECT plate_number_normalized FROM camera_events WHERE id = :ce"),
        {"ce": decision.camera_event_id},
    ).scalar()
    apartment_id = _owned_apartment_for_plate(
        db, user_id=actor_user_id, normalized=normalized or ""
    )
    if apartment_id is None:
        raise EntryNotOwned(
            f"decision {decision_id} does not relate to a vehicle of user "
            f"{actor_user_id}"
        )

    row = db.execute(
        text(
            "INSERT INTO access_entry_confirmations "
            "(decision_id, camera_event_id, user_id, apartment_id, response, created_at) "
            "VALUES (:d, :ce, :u, :a, :r, now()) "
            "ON CONFLICT (decision_id, user_id) DO UPDATE SET "
            "  response = EXCLUDED.response, "
            "  camera_event_id = EXCLUDED.camera_event_id, "
            "  apartment_id = EXCLUDED.apartment_id, "
            "  created_at = now() "
            "RETURNING response, created_at"
        ),
        {
            "d": decision_id,
            "ce": decision.camera_event_id,
            "u": actor_user_id,
            "a": apartment_id,
            "r": response,
        },
    ).mappings().one()
    write_audit(
        db,
        actor_user_id=actor_user_id,
        action="access.disputed_entry_response",
        entity_type="access_decision",
        entity_id=decision_id,
        # PD-safe (§11): без полного номера — только идентификаторы/ответ.
        details={"response": response, "apartment_id": apartment_id},
        ip_address=ip_address,
    )
    db.commit()
    return EntryConfirmationOutcome(
        decision_id=decision_id,
        response=row["response"],
        created_at=row["created_at"],
    )


# --------------------------- тумблер лимита места (§6.4, §10.3) ---------------------------


def toggle_resident_spot_limit(
    db: Session,
    *,
    actor_user_id: int,
    assignment_id: int,
    enabled: bool,
    ip_address: str | None = None,
) -> SpotLimitToggleOutcome:
    """Включить/выключить ``enforce_limit`` на закреплении СВОЕЙ квартиры (§6.4).

    Сценарий «2-я машина на 10 минут»: житель временно снимает лимит места своей
    квартиры (``enabled=False``) → авто сверх числа мест пускают без проверки
    занятости; ``enabled=True`` возвращает лимит. Граница владения (§6.4):
    закрепление должно относиться к approved-квартире пользователя, иначе
    ``SpotAssignmentNotOwned`` (403); нет такого закрепления →
    ``SpotAssignmentNotFound`` (404). Идемпотентно: повтор того же значения →
    ``replayed=True`` без второй аудит-строки. Аудит
    ``access.resident_toggle_spot_limit`` (PD-safe).
    """
    assignment = db.get(ParkingSpotAssignment, assignment_id)
    if assignment is None:
        raise SpotAssignmentNotFound(f"spot assignment {assignment_id} not found")
    if assignment.apartment_id not in approved_apartment_ids(db, actor_user_id):
        raise SpotAssignmentNotOwned(
            f"spot assignment {assignment_id} does not belong to user {actor_user_id}"
        )
    if bool(assignment.enforce_limit) == enabled:
        return SpotLimitToggleOutcome(
            assignment_id=assignment.id,
            enforce_limit=bool(assignment.enforce_limit),
            replayed=True,
        )
    assignment.enforce_limit = enabled
    db.flush()
    write_audit(
        db,
        actor_user_id=actor_user_id,
        action="access.resident_toggle_spot_limit",
        entity_type="parking_spot_assignment",
        entity_id=assignment.id,
        details={"enforce_limit": enabled},
        ip_address=ip_address,
    )
    db.commit()
    db.refresh(assignment)
    return SpotLimitToggleOutcome(
        assignment_id=assignment.id,
        enforce_limit=bool(assignment.enforce_limit),
        replayed=False,
    )


# --------------------------- READ-хелперы (§6.4) ---------------------------


def user_vehicle_plates(db: Session, apartment_ids: list[int]) -> list[str]:
    """Нормализованные номера авто, активно привязанных к квартирам пользователя."""
    if not apartment_ids:
        return []
    stmt = text(
        "SELECT DISTINCT v.plate_number_normalized "
        "FROM vehicles v JOIN vehicle_apartments va ON va.vehicle_id = v.id "
        "WHERE va.status = 'active' AND va.apartment_id IN :apts"
    ).bindparams(bindparam("apts", expanding=True))
    rows = db.execute(stmt, {"apts": apartment_ids}).scalars()
    return [p for p in rows if p]


# --------------------------- READ-списки (§6.4) ---------------------------
#
# Единый источник для клиентов без бизнес-логики (бот И TWA, §4 п.4-5): и REST-роутер
# ``api/resident.py``, и Telegram-бот зовут ОДНИ функции — SQL и граница владения не
# дублируются. Возвращают ``(rows, total)`` где ``rows`` — список dict (плоские
# строки БД); presentation (pydantic-DTO для API, текст для бота) делает клиент.

# Пагинация (общие дефолты для всех списков жителя).
DEFAULT_LIMIT = 50
MAX_LIMIT = 200

_VEHICLE_COLS = (
    "v.id, v.plate_number_original, v.plate_number_normalized, v.plate_country, "
    "v.plate_type, v.make, v.model, v.color, v.vehicle_class, v.status, "
    "v.blocked_reason, v.blocked_by_user_id, v.blocked_at"
)

_VEHICLE_OWNED = (
    "EXISTS (SELECT 1 FROM vehicle_apartments va WHERE va.vehicle_id = v.id "
    "AND va.status = 'active' AND va.apartment_id IN :apts)"
)


def approved_apartments(db: Session, user_id: int) -> list[dict]:
    """approved-квартиры пользователя с номером для выбора в UI (§6.4).

    Возвращает ``[{"id", "apartment_number"}]`` отсортированными по id. Нужен
    клиенту (боту/TWA), когда у жителя несколько квартир и требуется выбор.
    """
    apts = approved_apartment_ids(db, user_id)
    if not apts:
        return []
    stmt = text(
        "SELECT id, apartment_number FROM apartments WHERE id IN :apts ORDER BY id"
    ).bindparams(bindparam("apts", expanding=True))
    return [dict(r) for r in db.execute(stmt, {"apts": apts}).mappings()]


def list_resident_vehicles(
    db: Session, *, user_id: int, limit: int = DEFAULT_LIMIT, offset: int = 0
) -> tuple[list[dict], int]:
    """Авто, активно привязанные к approved-квартирам жителя (§6.4)."""
    apts = approved_apartment_ids(db, user_id)
    if not apts:
        return [], 0
    params = {"apts": apts}
    total = db.execute(
        text(f"SELECT count(*) FROM vehicles v WHERE {_VEHICLE_OWNED}").bindparams(
            bindparam("apts", expanding=True)
        ),
        params,
    ).scalar_one()
    rows = db.execute(
        text(
            f"SELECT {_VEHICLE_COLS} FROM vehicles v WHERE {_VEHICLE_OWNED} "
            "ORDER BY v.created_at DESC, v.id DESC LIMIT :limit OFFSET :offset"
        ).bindparams(bindparam("apts", expanding=True)),
        {**params, "limit": limit, "offset": offset},
    ).mappings()
    return [dict(r) for r in rows], total


def list_resident_passes(
    db: Session, *, user_id: int, status: str | None = None,
    limit: int = DEFAULT_LIMIT, offset: int = 0,
) -> tuple[list[dict], int]:
    """Пропуска квартир жителя ИЛИ созданные им самим (§6.4). Фильтр ``status``."""
    apts = approved_apartment_ids(db, user_id)
    conds = ["(created_by_user_id = :uid OR apartment_id IN :apts)"]
    params: dict = {"uid": user_id, "apts": apts or [-1]}
    if status is not None:
        conds.append("status = :status")
        params["status"] = status
    where = " WHERE " + " AND ".join(conds)
    total = db.execute(
        text(f"SELECT count(*) FROM access_passes {where}").bindparams(
            bindparam("apts", expanding=True)
        ),
        params,
    ).scalar_one()
    rows = db.execute(
        text(
            "SELECT id, pass_type, apartment_id, created_by_user_id, zone_id, "
            " plate_number_original, plate_number_normalized, valid_from, valid_until, "
            " max_entries, used_entries, status, source, created_at "
            f"FROM access_passes {where} "
            "ORDER BY created_at DESC, id DESC LIMIT :limit OFFSET :offset"
        ).bindparams(bindparam("apts", expanding=True)),
        {**params, "limit": limit, "offset": offset},
    ).mappings()
    return [dict(r) for r in rows], total


def list_resident_requests(
    db: Session, *, user_id: int, status: str | None = None,
    limit: int = DEFAULT_LIMIT, offset: int = 0,
) -> tuple[list[dict], int]:
    """Заявки жителя на постоянный авто: созданные им ИЛИ по его квартирам (§6.4)."""
    apts = approved_apartment_ids(db, user_id)
    conds = ["(created_by_user_id = :uid OR apartment_id IN :apts)"]
    params: dict = {"uid": user_id, "apts": apts or [-1]}
    if status is not None:
        conds.append("status = :status")
        params["status"] = status
    where = " WHERE " + " AND ".join(conds)
    total = db.execute(
        text(f"SELECT count(*) FROM resident_access_requests {where}").bindparams(
            bindparam("apts", expanding=True)
        ),
        params,
    ).scalar_one()
    rows = db.execute(
        text(
            "SELECT id, apartment_id, created_by_user_id, vehicle_id, "
            " plate_number_original, plate_number_normalized, relation_type, status, "
            " reviewed_by_user_id, reviewed_at, review_comment, created_at "
            f"FROM resident_access_requests {where} "
            "ORDER BY created_at DESC, id DESC LIMIT :limit OFFSET :offset"
        ).bindparams(bindparam("apts", expanding=True)),
        {**params, "limit": limit, "offset": offset},
    ).mappings()
    return [dict(r) for r in rows], total


def list_resident_spot_assignments(db: Session, *, user_id: int) -> list[dict]:
    """Закрепления парковочных мест approved-квартир жителя (§6.4, «Моё место»).

    Возвращает плоские строки с кодом места, зоной (id/код/имя), типом владения,
    сроком, ``enforce_limit`` и занятостью (``occupied``/``spots`` — «занято X из
    Y»). Чужие квартиры не отдаются (граница владения §6.4). Закреплений у жителя
    немного — без пагинации.
    """
    apts = approved_apartment_ids(db, user_id)
    if not apts:
        return []
    stmt = text(
        "SELECT psa.id, psa.spot_id, ps.code AS spot_code, ps.zone_id, "
        " pz.code AS zone_code, pz.name AS zone_name, psa.apartment_id, "
        " psa.ownership_type, psa.valid_from, psa.valid_until, psa.status, "
        " psa.enforce_limit "
        "FROM parking_spot_assignments psa "
        "JOIN parking_spots ps ON ps.id = psa.spot_id "
        "JOIN parking_zones pz ON pz.id = ps.zone_id "
        "WHERE psa.apartment_id IN :apts "
        "ORDER BY psa.id DESC"
    ).bindparams(bindparam("apts", expanding=True))
    out: list[dict] = []
    for r in db.execute(stmt, {"apts": apts}).mappings():
        row = dict(r)
        occupied, spots = apartment_spot_occupancy(
            db, apartment_id=row["apartment_id"], zone_id=row["zone_id"]
        )
        row["occupied"] = occupied
        row["spots"] = spots
        out.append(row)
    return out


def list_resident_events(
    db: Session, *, user_id: int, limit: int = DEFAULT_LIMIT, offset: int = 0
) -> tuple[list[dict], int]:
    """События проезда по авто/квартирам жителя (§6.4: только свои события).

    Сопоставление: ``apartment_id`` ∈ approved-квартиры жителя ИЛИ
    ``plate_number_normalized`` ∈ номера авто его квартир (покрывает и постоянный
    авто, и taxi-pass, где apartment_id у события может отсутствовать).
    """
    apts = approved_apartment_ids(db, user_id)
    plates = user_vehicle_plates(db, apts)
    conds: list[str] = []
    params: dict = {}
    if apts:
        conds.append("apartment_id IN :apts")
        params["apts"] = apts
    if plates:
        conds.append("plate_number_normalized IN :plates")
        params["plates"] = plates
    if not conds:
        return [], 0
    where = " WHERE (" + " OR ".join(conds) + ")"
    binds = []
    if apts:
        binds.append(bindparam("apts", expanding=True))
    if plates:
        binds.append(bindparam("plates", expanding=True))
    total = db.execute(
        text(f"SELECT count(*) FROM access_events {where}").bindparams(*binds),
        params,
    ).scalar_one()
    rows = db.execute(
        text(
            "SELECT id, event_id, occurred_at, direction, gate_id, zone_id, "
            " apartment_id, plate_number_normalized, decision, reason "
            f"FROM access_events {where} "
            "ORDER BY occurred_at DESC, id DESC LIMIT :limit OFFSET :offset"
        ).bindparams(*binds),
        {**params, "limit": limit, "offset": offset},
    ).mappings()
    return [dict(r) for r in rows], total
