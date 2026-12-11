"""Async data-access service for the requests API (AUD5-ARCH-2, волна 1).

Весь прямой ORM/data-access слой роутера `api/requests/router.py` вынесен сюда
по образцу `api/shifts/service.py` (ARCH-05a): запросы (`select`/`db.execute`/
`db.scalar`), мутации (`db.add`/`commit`/`refresh`) и конструирование
ORM-объектов. Роутер остаётся тонким HTTP-слоем (auth-deps, парсинг запроса,
транспортный маппер workflow-payload, сериализация в схемы, HTTPException).

Функции принимают `db: AsyncSession` + plain-параметры и возвращают ORM-объекты
или примитивы; маппинг в response-схемы и raise HTTPException — в роутере.
AST-гейт `tests/api/test_requests_router_inventory.py` фиксирует отсутствие
прямого ORM в роутере на нуле.
"""

import logging
from typing import Any, Callable, Literal, Optional

from sqlalchemy import case, false, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, selectinload

from uk_management_bot.authz.catalog import get_action
from uk_management_bot.utils.auth_helpers import get_user_roles
from uk_management_bot.api.requests.elevator_fields import PersistedRequest
from uk_management_bot.api.requests.schemas import RequestCard
from uk_management_bot.config.settings import settings
from uk_management_bot.constants.categories import get_specialization_for_category
from uk_management_bot.constants.specializations import CANONICAL_SPECIALIZATIONS
from uk_management_bot.database.models.audit import AuditLog
from uk_management_bot.database.models.request import Request as RequestModel
from uk_management_bot.database.models.request_assignment import RequestAssignment
from uk_management_bot.database.models.request_comment import RequestComment
from uk_management_bot.database.models.user import User
from uk_management_bot.database.models.user_apartment import UserApartment
from uk_management_bot.services.request_access import resident_requests_clause
from uk_management_bot.database.models.apartment import Apartment
from uk_management_bot.utils.constants import ACCEPTANCE_MODE_RESIDENT, URGENCY_ORDER
from uk_management_bot.database.models.webhook_inbox import WebhookInbox
from uk_management_bot.services.elevator_service import resolve_request_elevator_async
from uk_management_bot.services.redis_pubsub import publish_request_event
from uk_management_bot.services.request_address import ResolvedAddress
from uk_management_bot.services.request_number_service import RequestNumberService
from uk_management_bot.services.webhook_payloads import emit_request_created
from uk_management_bot.utils.request_workflow import TERMINAL_STATUSES
from uk_management_bot.utils.shifts import is_on_shift_now_async
from uk_management_bot.utils.specializations import parse_specializations
from uk_management_bot.utils.workflow_predicates import (
    active_status_clause,
    pending_or_in_progress_clause,
    status_in_clause,
    terminal_status_clause,
)

logger = logging.getLogger(__name__)


async def latest_accepted_inbox(
    db: AsyncSession, request_number: str
) -> WebhookInbox | None:
    """Return the most recent accepted webhook_inbox row for the request, or None.

    Defensive ORDER BY id DESC LIMIT 1: in normal operation there's exactly
    one inbox row per infrasafe-originated request (alert.created or
    alert.engineer_required → accepted), but ordering protects against any
    future contract where a request_number is reused across replays.
    """
    return await db.scalar(
        select(WebhookInbox)
        .where(
            WebhookInbox.request_number == request_number,
            WebhookInbox.outcome == "accepted",
        )
        .order_by(WebhookInbox.id.desc())
        .limit(1)
    )


# AUD5-APIFE-3 — почему выборка канбана разделена на две части.
#
# Раньше это был ОДИН запрос `ORDER BY created_at DESC LIMIT 500` на всю доску.
# «Принято»/«Отменена» копятся вечно, поэтому после 500 строк с доски пропадали
# самые старые АКТИВНЫЕ карточки — ровно та работа, которую менеджер обязан
# видеть, — а `count` считался по обрезанному набору и врал.
#
# Теперь активные статусы отдаются целиком, каждая терминальная колонка —
# верхушкой в `terminal_limit` карточек, но с НАСТОЯЩИМ `count` из отдельного
# агрегата.
#
# Разбиение делается предикатом по `Request.status`, и это корректно, а не
# приблизительно: `normalize_status` не производит терминальный статус из
# нетерминального и не превращает терминальный в другой (её правила касаются
# только «Выполнена»+manager_confirmed и «Исполнено»+is_returned), поэтому
# дублировать нормализацию в SQL не требуется.
async def categories_of_specializations(db: AsyncSession, specializations: frozenset[str]) -> list[str]:
    """Значения `Request.category` в базе, чья специализация входит в набор.

    Специализация выводится из категории в Python (`get_specialization_for_category`):
    старые русские подписи, «Интернет» → электрик, неизвестное → разнорабочий.
    Повторить это правило в SQL нельзя, поэтому берём различные категории базы
    (их единицы) и фильтруем дальше по `category IN (...)`.
    """
    present = (await db.execute(select(RequestModel.category).distinct())).scalars().all()
    return [c for c in present if get_specialization_for_category(c) in specializations]


async def active_specialization_counts(
    db: AsyncSession, *, executor_id: Optional[int], category: Optional[str],
) -> dict[str, int]:
    """Рабочие заявки по специализациям: «Принято» и «Отменена» не считаются."""
    stmt = select(RequestModel.category, func.count()).where(active_status_clause())
    if executor_id:
        stmt = stmt.filter(RequestModel.executor_id == executor_id)
    if category:
        stmt = stmt.filter(RequestModel.category == category)
    counts = dict.fromkeys(CANONICAL_SPECIALIZATIONS, 0)
    for cat, n in (await db.execute(stmt.group_by(RequestModel.category))).all():
        spec = get_specialization_for_category(cat)
        counts[spec] = counts.get(spec, 0) + n
    return counts


async def kanban_rows(
    db: AsyncSession,
    *,
    executor_id: Optional[int],
    category: Optional[str],
    terminal_limit: int,
    spec_categories: Optional[list[str]] = None,
) -> tuple[list, list, dict]:
    """→ (active_rows, terminal_rows, terminal_totals) для доски менеджера.

    Строки — пары (Request, executor User|None); totals — {статус: count}
    по терминальным статусам (настоящий агрегат, не длина обрезка).
    ``spec_categories`` — категории выбранных специализаций; ``None`` — без фильтра.
    """
    ExecutorUser = aliased(User)

    def _scoped(stmt):
        """Фильтры запроса — одни и те же для всех частей выборки и агрегата."""
        if executor_id:
            stmt = stmt.filter(RequestModel.executor_id == executor_id)
        if category:
            stmt = stmt.filter(RequestModel.category == category)
        if spec_categories is not None:
            stmt = stmt.filter(RequestModel.category.in_(spec_categories))
        return stmt

    def _cards_query():
        return _scoped(
            select(RequestModel, ExecutorUser)
            .outerjoin(ExecutorUser, RequestModel.executor_id == ExecutorUser.id)
        # Tiebreak по PK обязателен именно из-за обрезки: у заявок, созданных в
        # одну секунду, порядок по created_at не определён, и «верхушка» в
        # терминальной колонке зависела бы от порядка сканирования. У Request PK
        # это `request_number` формата YYMMDD-NNN — лексикографический порядок
        # совпадает с хронологическим.
        ).order_by(RequestModel.created_at.desc(), RequestModel.request_number.desc())

    active_rows = (await db.execute(_cards_query().where(active_status_clause()))).all()

    # По одному запросу на терминальный статус: общий лимит на всю терминальную
    # часть отдал бы весь бюджет одному статусу (сортировка по дате), и «Отменена»
    # голодала бы при большом числе «Принято».
    terminal_rows: list = []
    for st in TERMINAL_STATUSES:
        terminal_rows.extend(
            (
                await db.execute(
                    _cards_query()
                    .where(RequestModel.status == st)
                    .limit(terminal_limit)
                )
            ).all()
        )

    terminal_totals = dict(
        (
            await db.execute(
                _scoped(
                    select(RequestModel.status, func.count())
                    .where(terminal_status_clause())
                ).group_by(RequestModel.status)
            )
        ).all()
    )
    return active_rows, terminal_rows, terminal_totals


RequestListView = Literal["own", "assigned"]


async def assigned_to_executor_clause(db: AsyncSession, user: User):
    """OR-условие «заявка назначена этому исполнителю» для списка.

    1. индивидуальное активное назначение на `user.id`;
    2. групповое активное назначение по канон-специализации исполнителя —
       ТОЛЬКО пока он на смене сейчас (окно по времени, канон `utils/shifts`;
       голый `Shift.status == "active"` держал пул открытым после конца смены);
    3. legacy-fallback `Request.executor_id` (строки до RequestAssignment).

    Специализации — через канон `parse_specializations` (алиасы `electric`→
    `electrician`, CSV/JSON-хранение). Раньше здесь была пятая копия правил
    с сырым сравнением, из-за чего групповые заявки пропадали из списка при
    том, что `check_request_access` их пропускал.

    Джокер `universal` здесь НЕ РАСШИРЯЕТСЯ (токен в `specs` попадает как есть,
    wildcard-сопоставления нет) — паритет с `get_group_pool_query`
    (`request_handler_service.py`), там же причина и условие снятия.
    """
    individual_sub = select(RequestAssignment.request_number).where(
        RequestAssignment.executor_id == user.id,
        RequestAssignment.status == "active",
    )
    conditions = [
        RequestModel.request_number.in_(individual_sub),
        RequestModel.executor_id == user.id,
    ]
    specs = parse_specializations(user)
    if specs and await is_on_shift_now_async(db, user.id):
        conditions.append(RequestModel.request_number.in_(_group_assignment_sub(specs)))
    return or_(*conditions)


def _group_assignment_sub(specs):
    """Номера заявок с активным групповым назначением на одну из `specs`.

    Общий SQL-кусок списка (`assigned_to_executor_clause`) и пула
    (`claim_pool_rows`): сравнение сырым `IN`, джокер не расширяется (см.
    докстринг `assigned_to_executor_clause`).
    """
    return select(RequestAssignment.request_number).where(
        RequestAssignment.assignment_type == "group",
        RequestAssignment.group_specialization.in_(specs),
        RequestAssignment.status == "active",
    )


# Срочные — первыми; неизвестная/пустая срочность — в конец (ниже low).
_URGENCY_RANK = case(URGENCY_ORDER, value=RequestModel.urgency, else_=0)


async def claim_pool_rows(
    db: AsyncSession, *, user: User, limit: int, offset: int,
) -> tuple[bool, list[RequestModel]]:
    """Кандидаты во вкладку «Взять»: `(on_shift, заявки)`.

    Это только SQL-ПРЕДФИЛЬТР (как пул бота `get_group_pool_query`): группа по
    специализации, назначение ещё не взято, статус ждёт исполнителя. Финальный
    ответ «может взять прямо сейчас» даёт канон взятия
    (`workflow_runner.claimable_by_actor_async`) — роутер обязан его применить.

    Порядок: срочность ↓, затем очередь (created_at ↑, tiebreak по номеру).
    Не на смене → `(False, [])` без запросов к заявкам.
    """
    if not await is_on_shift_now_async(db, user.id):
        return False, []
    specs = parse_specializations(user)
    if not specs:
        return True, []
    unclaimed = _group_assignment_sub(specs).where(
        RequestAssignment.executor_id.is_(None))
    result = await db.execute(
        select(RequestModel)
        .where(RequestModel.request_number.in_(unclaimed),
               pending_or_in_progress_clause())
        .options(
            selectinload(RequestModel.apartment_obj).selectinload(Apartment.building),
            selectinload(RequestModel.building_obj),
        )
        .order_by(_URGENCY_RANK.desc(), RequestModel.created_at.asc(),
                  RequestModel.request_number.asc())
        # ⚠️ offset/limit режут КАНДИДАТОВ до финального фильтра каноном: если
        # предфильтр и канон разойдутся (напр. группа `universal`), страница
        # может прийти короче limit. Пул мал, клиенту это не мешает; при росте —
        # добирать страницу до limit после финального фильтра.
        .offset(offset)
        .limit(limit)
    )
    return True, list(result.scalars().all())


async def list_requests_rows(
    db: AsyncSession,
    *,
    user: User,
    view: Optional[RequestListView] = None,
    statuses: Optional[list[str]],
    category: Optional[str],
    executor_id: Optional[int],
    source: Optional[str],
    limit: int,
    offset: int,
    accepted_window: Optional[tuple] = None,
) -> list:
    """Список заявок с server-enforced object-level scoping.

    `view` — режим просмотра, который выбирает КЛИЕНТ, и который может только
    СУЖАТЬ выборку (оба режима привязаны к `user.id`):
      * `own`      — поданные этим пользователем и заявки по квартирам, где он
        одобренный жилец, при любом наборе ролей;
      * `assigned` — назначения этого исполнителя (см.
        `assigned_to_executor_clause`), при любом наборе ролей; без роли
        `executor` — пусто (паритет с каноном доступа: executor-причины
        требуют роль);
      * None       — прежний режим по ролям: менеджер видит всё, исполнитель —
        назначения, остальные — своё (совместимость с вызывающими без режима;
        регресс-гард на H-3, security-audit 2026-05-29).

    Клиентский параметр не является authz-входом: расширить выборку он не
    может by construction — именно этим был опасен прежний `scope` до H-3.
    """
    ExecutorUser = aliased(User)
    query = (
        select(RequestModel, ExecutorUser)
        .outerjoin(ExecutorUser, RequestModel.executor_id == ExecutorUser.id)
    )
    user_roles = get_user_roles(user)
    # Режим без `view` — прежняя ветка по ролям; менеджер без `view` → mode=None → без фильтра.
    mode = view
    if mode is None and not get_action("requests.read_all").allows(user_roles):
        mode = "assigned" if get_action("requests.execute").allows(user_roles) else "own"
    if mode == "own":
        # Свои + по своим квартирам (правило `apartment_resident` канона).
        query = query.filter(resident_requests_clause(user.id))
    elif mode == "assigned":
        query = query.filter(
            await assigned_to_executor_clause(db, user)
            if get_action("requests.execute").allows(user_roles)
            else false()
        )
    if statuses:
        query = query.filter(status_in_clause(statuses))
    if category:
        query = query.filter(RequestModel.category == category)
    if executor_id:
        query = query.filter(RequestModel.executor_id == executor_id)
    if source:
        query = query.filter(RequestModel.source == source)
    if accepted_window is not None:
        # Окно приёмки — полуоткрытое UTC-окно бизнес-дней (из роутера).
        start, end = accepted_window
        query = query.filter(RequestModel.completed_at >= start,
                             RequestModel.completed_at < end)

    # Tiebreak по PK обязателен из-за offset-пагинации: у заявок одной секунды
    # порядок по created_at не определён, и строки дублировались/пропадали бы
    # между страницами. `request_number` (YYMMDD-NNN) лексикографически
    # совпадает с хронологией — как в `kanban_rows`.
    result = await db.execute(
        query.order_by(RequestModel.created_at.desc(), RequestModel.request_number.desc())
        .offset(offset)
        .limit(limit)
    )
    return result.all()


async def acceptance_rows(db: AsyncSession, *, user: User) -> list:
    """Requests pending acceptance: own + apartment neighbors, status=Исполнено."""
    apt_result = await db.execute(
        select(UserApartment.apartment_id).where(
            UserApartment.user_id == user.id,
            UserApartment.status == "approved",
        )
    )
    apt_ids = [row[0] for row in apt_result.all()]

    conditions = [RequestModel.user_id == user.id]
    if apt_ids:
        conditions.append(RequestModel.apartment_id.in_(apt_ids))

    ExecutorUser = aliased(User)
    result = await db.execute(
        select(RequestModel, ExecutorUser)
        .outerjoin(ExecutorUser, RequestModel.executor_id == ExecutorUser.id)
        .where(
            or_(*conditions),
            RequestModel.status == "Исполнено",
            # Defense-in-depth (security-review 2026-08-22): staff-заявка с
            # менеджерской приёмкой в «Исполнено» не попадает по построению
            # (MANAGER_CONFIRM для неё терминален), но список приёмки не
            # должен показывать её и легаси/ручным строкам — принять её
            # всё равно нельзя (гарды канона).
            RequestModel.acceptance_mode == ACCEPTANCE_MODE_RESIDENT,
        )
        .order_by(RequestModel.updated_at.desc())
        .limit(20)
    )
    return result.all()


class AddressAlreadyBound(Exception):
    """У заявки уже есть адрес из справочника — перепривязка не делается."""


async def bind_address(db: AsyncSession, request_number: str, resolved, actor_id: int) -> bool:
    """Привязать адрес из справочника к заявке с legacy-текстом.

    Решение владельца 2026-11-07: заявка без адреса из справочника не уходит в
    работу (`plan_transition`); этим путём менеджер её «чинит». Исходный текст
    («4g 10 etaj» — там бывает этаж/подъезд) не теряется: дописывается в
    примечания для исполнителя и уходит в аудит.

    → False, если заявки нет; AddressAlreadyBound — адрес уже из справочника.
    """
    from uk_management_bot.database.models.audit import AuditLog

    req = (await db.execute(
        select(RequestModel).where(RequestModel.request_number == request_number).with_for_update()
    )).scalar_one_or_none()
    if req is None:
        return False
    if any(fk is not None for fk in (req.apartment_id, req.building_id, req.yard_id)):
        raise AddressAlreadyBound(request_number)

    old_address = (req.address or "").strip()
    req.address_type = resolved.address_type
    req.apartment_id = resolved.apartment_id
    req.building_id = resolved.building_id
    req.yard_id = resolved.yard_id
    req.address = resolved.canonical_address
    if old_address:
        note = f"Исходный адрес: {old_address}"  # html-raw: notes заявки (БД), экранируется в точке вывода
        req.notes = f"{req.notes}\n{note}" if req.notes else note  # html-raw: notes (БД), экранируется при выводе
    db.add(AuditLog(user_id=actor_id, action="request.address_bound", details={
        "request_number": request_number,
        "old_address": old_address,
        "address_type": resolved.address_type,
        "address": resolved.canonical_address,
    }))
    await db.commit()
    return True


async def request_with_executor(db: AsyncSession, request_number: str):
    """→ (Request, executor User|None) | None."""
    ExecutorUser = aliased(User)
    result = await db.execute(
        select(RequestModel, ExecutorUser)
        .outerjoin(ExecutorUser, RequestModel.executor_id == ExecutorUser.id)
        .where(RequestModel.request_number == request_number)
    )
    return result.first()


async def persist_request(
    db: AsyncSession,
    *,
    user_id: int,
    category: str,
    urgency: str,
    description: str,
    source: str,
    resolved: ResolvedAddress,
    webhook_tag: str,
    elevator_id: Optional[int] = None,
    elevator_operational: Optional[bool] = None,
    allow_under_works: bool = False,
    language: str = "ru",
    schedule_notify: Optional[Callable[..., Any]] = None, preferred_executor_id: Optional[int] = None,
) -> PersistedRequest:
    """Общий create-хелпер: номер + структурный адрес + outbox + savepoint-retry.

    Транзакц. граница (ARCH-113): INSERT(request) + enqueue outbox эмитятся в
    ОДНОМ commit (нет заявки без webhook-события). PR5: номер — атомарный
    счётчик дня (RequestNumberService.next_number_async, та же транзакция;
    прежний COUNT(*)+1 переиспользовал номер после удаления строки). Retry на
    IntegrityError сохранён как defense-in-depth (rollback отменяет и
    counter-инкремент → повтор с чистой транзакцией и СВЕЖИМ объектом —
    переиспользование detached-инстанса после rollback ненадёжно).
    Адрес/FK/source — из резолвера.

    Лифт (Р11, Ф4a-1): ``resolve_request_elevator_async`` — единая проверка
    (категория «лифт» требует оба поля; указанный лифт пригоден); при
    выключенном флаге поля игнорируются. ``ElevatorValidationError`` — наверх,
    роутер мапит в 422. Проверка ДО выдачи номера — отказ не жжёт счётчик.
    Возвращает ``PersistedRequest`` — заявку вместе с уже загруженным лифтом,
    чтобы ответ POST не перечитывал его.

    Р18: ``allow_under_works`` — лазейка персонала для лифта «В ремонте»/«На ТО».
    Житель (TWA) вызывает с дефолтом False и получает 409; инспектор — True
    (он на объекте и видит статус сам). Решение вызывающего роутера по роли
    эндпоинта, а не по телу запроса. ``language`` — язык подписи лифта в теле
    409 (тот же ``card_language(user)``, что у карточки ответа).
    A9-P2-7: транзакция закрыта ДО Redis/диспетча; диспетч синхронный (только
    БД, свои сессии), уведомление — ``schedule_notify`` (BackgroundTasks).
    """
    # Дом заявки — из разрешённого адреса (уровень building) или дом квартиры
    # (уровень apartment); двор → лифт привязать нельзя (security-ревью T6).
    binding = await resolve_request_elevator_async(
        db, category=category, elevator_id=elevator_id,
        elevator_operational=elevator_operational, enabled=settings.ELEVATORS_ENABLED,
        building_id=resolved.building_id, apartment_id=resolved.apartment_id,
        allow_under_works=allow_under_works, language=language,
    )

    async def _attempt(number: str) -> RequestModel:
        req = RequestModel(
            request_number=number,
            user_id=user_id,
            category=category,
            urgency=urgency,
            description=description,
            address=resolved.canonical_address,
            apartment_id=resolved.apartment_id,
            building_id=resolved.building_id,
            yard_id=resolved.yard_id,
            address_type=resolved.address_type,
            status="Новая",
            source=source,
            # A9-P2-11: вход API фото не принимает — фото идут через
            # media_proxy маркером {"media_id", "type"}.
            media_files=[],
            elevator_id=binding.elevator_id,
            elevator_operational=binding.elevator_operational,
        )
        db.add(req)
        # Outbox в той же транзакции (source-тег в метаданные, НЕ в wire-payload).
        await emit_request_created(db, req, source=webhook_tag)
        await db.commit()
        await db.refresh(req)
        return req

    try:
        req = await _attempt(await RequestNumberService.next_number_async(db))
    except IntegrityError:
        await db.rollback()
        req = await _attempt(await RequestNumberService.next_number_async(db))
    await db.commit()  # refresh открыл читающую tx; rollback экспайрил бы объекты

    # Redis pub/sub — best-effort, уже после durable-commit.
    await publish_request_event(
        "request.created", RequestCard.model_validate(req).model_dump(mode="json")
    )

    # FEAT-группы: авто-dispatch на группу-специализацию (Новая→В работе + group)
    # через канонический run_command + realtime status_changed. Best-effort.
    # refresh — чтобы карточка ответа отразила актуальный статус (В работе).
    from uk_management_bot.services.dispatch import auto_dispatch_created_request_async
    await auto_dispatch_created_request_async(
        req.request_number, category, schedule_notify=schedule_notify, preferred_executor_id=preferred_executor_id)
    await db.refresh(req)
    await db.commit()  # отдать соединение в пул до сериализации ответа
    return PersistedRequest(request=req, elevator=binding.elevator)


async def category_of(db: AsyncSession, request_number: str) -> Optional[str]:
    return await db.scalar(
        select(RequestModel.category).where(
            RequestModel.request_number == request_number
        )
    )


async def executor_id_of(db: AsyncSession, request_number: str) -> Optional[int]:
    """Текущий исполнитель — для исключения из подбора при переназначении."""
    return await db.scalar(
        select(RequestModel.executor_id).where(
            RequestModel.request_number == request_number
        )
    )


async def request_for_update(
    db: AsyncSession, request_number: str
) -> Optional[RequestModel]:
    """Заявка под row-lock для edit-ветки PATCH."""
    result = await db.execute(
        select(RequestModel)
        .where(RequestModel.request_number == request_number)
        .with_for_update()
    )
    return result.scalar_one_or_none()


async def assignments_for(
    db: AsyncSession, request_number: str
) -> list[RequestAssignment]:
    return (
        (
            await db.execute(
                select(RequestAssignment).where(
                    RequestAssignment.request_number == request_number,
                )
            )
        )
        .scalars()
        .all()
    )


# Потолок одного значения в details аудита: старое значение могло попасть в БД
# в обход лимитов API (бот пишет напрямую), а audit_logs не должен разрастаться
# на копиях длинных текстов.
AUDIT_VALUE_MAX_LEN = 2000


def _audit_value(value):
    """Значение для details аудита; длинная строка усекается с маркером `…[+N]`."""
    if isinstance(value, str) and len(value) > AUDIT_VALUE_MAX_LEN:
        return f"{value[:AUDIT_VALUE_MAX_LEN]}…[+{len(value) - AUDIT_VALUE_MAX_LEN}]"
    return value


async def apply_request_edits(
    db: AsyncSession, req: RequestModel, updates: dict, *, actor: User
) -> list[str]:
    """Прямые правки не-workflow полей: setattr + audit + commit. → изменившиеся поля.

    A9-P3-13: правка пишет `audit_logs` (action `request_fields_edited`, старое и
    новое значение каждого изменившегося поля) в той же транзакции — раньше
    менеджер/исполнитель меняли заявку без следа. No-op правка аудит не пишет.
    """
    old_values = {f: getattr(req, f) for f in updates}
    for field, value in updates.items():
        setattr(req, field, value)
    changed = [f for f in updates if old_values[f] != getattr(req, f)]

    if changed:
        db.add(AuditLog(
            user_id=actor.id,
            telegram_user_id=actor.telegram_id,
            action="request_fields_edited",
            details={
                "request_number": req.request_number,
                "status": req.status,
                "fields": {
                    f: {"old": _audit_value(old_values[f]),
                        "new": _audit_value(getattr(req, f))}
                    for f in changed
                },
            },
        ))
    await db.commit()
    await db.refresh(req)
    return changed


async def comments_for(
    db: AsyncSession, *, request_number: str, include_internal: bool
) -> list[RequestComment]:
    query = select(RequestComment).where(
        RequestComment.request_number == request_number
    )
    if not include_internal:
        query = query.where(RequestComment.is_internal == False)  # noqa: E712

    result = await db.execute(query.order_by(RequestComment.created_at.asc()))
    return result.scalars().all()


async def create_comment(
    db: AsyncSession,
    *,
    request_number: str,
    user_id: int,
    text: str,
    is_internal: bool,
    comment_type: str = "clarification",
) -> RequestComment:
    comment = RequestComment(
        request_number=request_number,
        user_id=user_id,
        comment_type=comment_type,
        comment_text=text,
        is_internal=is_internal,
        media_files=[],
    )
    db.add(comment)
    await db.commit()
    await db.refresh(comment)
    return comment


async def request_by_number(
    db: AsyncSession, request_number: str
) -> Optional[RequestModel]:
    result = await db.execute(
        select(RequestModel).where(RequestModel.request_number == request_number)
    )
    return result.scalar_one_or_none()


async def user_by_id(db: AsyncSession, user_id: int) -> Optional[User]:
    result = await db.execute(select(User).where(User.id == user_id))
    return result.scalar_one_or_none()
