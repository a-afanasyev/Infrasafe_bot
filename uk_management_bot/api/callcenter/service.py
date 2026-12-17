"""Сервис-слой call-центра (AUD5-ARCH-2 волна 2, ARCH-05a-канон).

Module-level async функции `(db, *, plain-параметры) -> ORM|примитивы`.
HTTPException, парсинг и сериализация — в router.py.
"""
import json
from dataclasses import dataclass
from typing import Any, Callable, Optional

from sqlalchemy import false, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from uk_management_bot.api.requests.elevator_fields import PersistedRequest
from uk_management_bot.config.settings import settings
from uk_management_bot.database.models.apartment import Apartment
from uk_management_bot.database.models.audit import AuditLog
from uk_management_bot.database.models.building import Building
from uk_management_bot.database.models.user import User
from uk_management_bot.database.models.request import Request
from uk_management_bot.services.elevator_service import resolve_request_elevator_async
from uk_management_bot.services.request_address import list_available_request_addresses_async
from uk_management_bot.services.request_number_service import RequestNumberService
from uk_management_bot.utils.auth_helpers import legacy_role_filter
from uk_management_bot.utils.constants import ACCEPTANCE_MODE_RESIDENT
from uk_management_bot.utils.sql_search import (
    ci_contains_any,
    escape_like as _escape_like,
    is_postgres,
)
from uk_management_bot.database.roles_type import roles_contain


# Чем в базе разделяют цифры номера: «+998 (90) 000-00-01».
_PHONE_SEPARATORS = (" ", "-", "(", ")", "+")


def _phone_digits(column, *, pg: bool):
    """Номер без разделителей — для сравнения по цифрам."""
    if pg:
        return func.regexp_replace(column, r"\D", "", "g")
    # sqlite (тесты) regexp_replace не знает — снимаем известные разделители.
    for separator in _PHONE_SEPARATORS:
        column = func.replace(column, separator, "")
    return column


# A12-07: номер звонящего — это весь национальный номер (9 цифр), а не его кусок.
CALLER_NUMBER_DIGITS = 9


def is_whole_number(digits: str) -> bool:
    """Набран номер целиком: только ASCII-цифры (`isdigit` пропускает «²» и
    арабо-индийские), не меньше национального номера."""
    return digits.isascii() and digits.isdigit() and len(digits) >= CALLER_NUMBER_DIGITS


def is_callers_number(phone: str | None, digits: str) -> bool:
    """Номер жителя оканчивается на набранные цифры (код страны можно не набирать)."""
    if not is_whole_number(digits):
        return False
    return "".join(ch for ch in phone or "" if ch.isdigit()).endswith(digits)


async def record_resident_lookup(db: AsyncSession, *, actor_id: int, by: str, user_ids: list[int]) -> None:
    """Журнал: кто и кого нашёл в колл-центре. Сам номер и имя не пишутся."""
    db.add(AuditLog(action="callcenter.resident_lookup", user_id=actor_id,
                    details=json.dumps({"by": by, "matched_user_ids": user_ids})))
    await db.commit()


async def search_approved_applicants(db: AsyncSession, *, q: str, whole_number: bool = False):
    """Поиск approved-жителей по телефону/имени/фамилии (лимит 10).

    Запрос из одних цифр — это номер звонящего: ищем по цифрам номера, как бы
    он ни был записан (с пробелами, дефисами, скобками). `whole_number` — только
    совпадение номера целиком (диспетчер): подстрокой справочник не перебрать."""
    if whole_number and not is_whole_number(q):
        return []  # инвариант сервиса, а не только роутера: в LIKE уходят одни цифры
    escaped_q = _escape_like(q)
    pattern = f"%{escaped_q}%"
    digits = _phone_digits(User.phone, pg=is_postgres(db))
    if whole_number:
        matches = digits.like(f"%{q}")
    else:
        matches = or_(
            ci_contains_any((User.phone, User.first_name, User.last_name), pattern, is_postgres=is_postgres(db)),
            # Цифры не содержат спецсимволов LIKE — экранирование не нужно.
            digits.like(f"%{q}%") if q.isdigit() else false(),
        )

    # Single query with subquery for request count to avoid N+1
    count_subq = (
        select(func.count(Request.request_number))
        .where(Request.user_id == User.id)
        .correlate(User)
        .scalar_subquery()
    )

    result = await db.execute(
        select(
            User.id,
            User.first_name,
            User.last_name,
            User.phone,
            count_subq.label("requests_count"),
        ).where(
            # Только approved-жители: менеджер не должен выбрать того, кому потом
            # нельзя создать заявку (план «Обходчик», R52).
            User.status == "approved",
            or_(
                roles_contain(User.roles, "applicant"),
                legacy_role_filter("applicant"),
            ),
            matches,
        ).limit(10)
    )
    return result.all()


async def user_by_id(db: AsyncSession, user_id: int) -> User | None:
    return await db.get(User, user_id)


def _apartment_order(number: str) -> tuple[int, str]:
    """Номера квартир — строки: «7» раньше «12», буквенные — в конце."""
    digits = "".join(ch for ch in number if ch.isdigit())
    return (int(digits) if digits else 10**9, number)


async def list_building_apartments(db: AsyncSession, building_id: int) -> list[Apartment] | None:
    """Активные квартиры активного дома по возрастанию номера; None — дома нет."""
    building = await db.get(Building, building_id)
    if building is None or not building.is_active:
        return None
    rows = (await db.execute(
        select(Apartment).where(Apartment.building_id == building_id, Apartment.is_active.is_(True))
    )).scalars().all()
    return sorted(rows, key=lambda a: _apartment_order(a.apartment_number))


async def list_resident_apartments(db: AsyncSession, user_id: int) -> list[dict]:
    """Квартиры жителя (approved-привязки) — те же, что он сам видит при подаче заявки."""
    return (await list_available_request_addresses_async(db, user_id))["apartments"]


async def persist_call_center_request(
    db: AsyncSession,
    *,
    owner_id: int,
    category: str,
    urgency: str,
    description: str,
    apartment_id: int | None,
    building_id: int | None = None,
    yard_id: int | None = None,
    address: str,
    address_type: str,
    notes: str | None,
    elevator_id: int | None = None,
    elevator_operational: bool | None = None,
    acceptance_mode: str | None = None,
    schedule_notify: Callable[..., Any] | None = None,
) -> PersistedRequest:
    """Создание заявки call-центра: атомарный номер, insert, авто-dispatch.

    PR5: атомарный счётчик дня (раньше COUNT(*)+1 без retry — коллизия
    после удаления строки роняла запрос 500-кой).

    Адрес — ровно один FK (CHECK ck_requests_address_type_fk): ``apartment_id``,
    ``building_id`` или ``yard_id`` из справочника — роутер даёт согласованный
    ``address_type``.
    Лифт (Р11, Ф4a-1) — единая проверка ``resolve_request_elevator_async``
    ДО выдачи номера; ``ElevatorValidationError`` наверх (роутер → 422).
    Р18 запрет на лифт «В ремонте»/«На ТО» здесь НЕ применяется
    (``allow_under_works=True``): оператор на линии видит статус в карточке и
    решает сам — через этот же путь идёт и «Создать ремонт» из дашборда.
    ``acceptance_mode=None`` → прежний дефолт ('resident').
    """
    # Дом заявки: building_id (уровень дома) или дом квартиры жителя; при
    # свободном legacy-адресе дома нет → лифт привязать нельзя (security-ревью T6).
    binding = await resolve_request_elevator_async(
        db, category=category, elevator_id=elevator_id,
        elevator_operational=elevator_operational, enabled=settings.ELEVATORS_ENABLED,
        building_id=building_id, apartment_id=apartment_id, allow_under_works=True,
    )
    request_number = await RequestNumberService.next_number_async(db)

    req = Request(
        request_number=request_number,
        user_id=owner_id,
        category=category,
        urgency=urgency,
        description=description,
        apartment_id=apartment_id,
        building_id=building_id,
        yard_id=yard_id,
        address=address,
        address_type=address_type,
        status="Новая",
        source="call_center",
        notes=notes,
        media_files=[],
        elevator_id=binding.elevator_id,
        elevator_operational=binding.elevator_operational,
        acceptance_mode=acceptance_mode or ACCEPTANCE_MODE_RESIDENT,
    )
    db.add(req)
    # Outbox в той же транзакции, как у остальных путей создания
    # (`api/requests/service.py`, бот): раньше InfraSafe узнавал о заявке
    # колл-центра только из сверки.
    from uk_management_bot.services.webhook_payloads import emit_request_created
    await emit_request_created(db, req, source="call_center")
    await db.commit()
    await db.refresh(req)
    # A9-P2-7: refresh открыл читающую транзакцию — закрыть до диспетча (как
    # в persist_request); уведомление о назначении — через schedule_notify.
    await db.commit()

    # FEAT-группы (followup #1): call-center — ещё один канал создания. Авто-dispatch
    # на группу-специализацию (Новая→В работе + group) через канонический
    # run_command, как в persist_request (twa/inspector) и боте. Best-effort —
    # ошибка не валит уже-созданную заявку. refresh — чтобы карточка отразила статус.
    from uk_management_bot.services.dispatch import auto_dispatch_created_request_async
    await auto_dispatch_created_request_async(
        req.request_number, category, schedule_notify=schedule_notify)
    await db.refresh(req)
    await db.commit()
    return PersistedRequest(request=req, elevator=binding.elevator)


@dataclass(frozen=True)
class AddressSuggestion:
    options: list[dict]
    ai_used: bool
    category: Optional[str] = None
    urgency: Optional[str] = None


def _match_directory(db, scope: str, hint: Optional[str], text: str) -> list[dict]:
    """Поиск по справочнику — тот же матчер, что у staff-групп (синхронный,
    исполняется через ``AsyncSession.run_sync`` на соединении запроса)."""
    from uk_management_bot.services.group_intake.address_match import _match_staff_address_sync

    options = _match_staff_address_sync(db, scope, hint, text)
    if not options and scope == "yard":
        # ИИ сказал «двор», а дворов не нашлось — дома тоже варианты.
        options = _match_staff_address_sync(db, "building", hint, text)
    return options


async def suggest_address(db: AsyncSession, address_text: str,
                          description: Optional[str]) -> AddressSuggestion:
    """Адрес со слов звонящего → варианты двора/дома из справочника.

    Как в Group Intake: ИИ (классификатор групп) вытаскивает подсказку адреса и
    уровень, детерминированный матчер ищет по справочнику с транслитом и
    номерами домов из текста. ИИ не ответил / не счёл заявкой — матчер идёт по
    самому тексту (номера домов), так что варианты бывают и без ИИ.
    """
    from uk_management_bot.api.callcenter import llm_budget
    from uk_management_bot.services.group_intake.classifier import (
        ClassificationResult,
        Outcome,
        classify_message,
    )

    message = f"{description}\nАдрес: {address_text}" if description else f"Адрес: {address_text}"  # html-raw: текст для модели, не HTML-сообщение
    # A12-P3-01: бюджет исчерпан → без ИИ, матчер идёт по самому тексту.
    if await llm_budget.callcenter_llm_allowed():
        result = await classify_message(message, retry_allowed=llm_budget.callcenter_llm_allowed)
    else:
        result = ClassificationResult(outcome=Outcome.PROCESSING_ERROR)
    ai_used = result.outcome is Outcome.REQUEST
    scope = result.location_scope if ai_used else "unknown"
    hint = result.address_hint if ai_used else None
    options = await db.run_sync(_match_directory, scope, hint, address_text)
    return AddressSuggestion(
        options=options,
        ai_used=ai_used,
        category=result.category if ai_used else None,
        urgency=result.urgency if ai_used else None,
    )
