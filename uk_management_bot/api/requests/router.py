"""HTTP-слой заявок (AUD5-ARCH-2, волна 1: тонкий роутер).

Весь прямой ORM/data-access вынесен в `api/requests/service.py` (образец —
`api/shifts/service.py`, ARCH-05a). Здесь остаются: auth-deps, парсинг запроса,
транспортный маппер workflow-payload, сериализация в схемы (`_make_request_card`),
HTTPException и best-effort пост-обработка (realtime, background-уведомления).
AST-гейт `tests/api/test_requests_router_inventory.py` держит прямой ORM
роутера на нуле.
"""

import html
import logging
from typing import Optional
from fastapi import (
    APIRouter, BackgroundTasks, Depends, HTTPException, Query, status, Request,
)
from sqlalchemy.ext.asyncio import AsyncSession

from uk_management_bot.api.dependencies import get_db, get_current_user, require_action
from uk_management_bot.authz import get_action, has_action_roles
from uk_management_bot.utils.auth_helpers import get_user_roles
from uk_management_bot.api.dependencies_access import check_request_access, is_assigned_executor
from uk_management_bot.services.request_address import (
    resolve_request_address_async,
    AddressResolutionError,
)
from uk_management_bot.api.elevators.errors import http_error as elevator_http_error
from uk_management_bot.api.requests import service as svc
from uk_management_bot.api.requests.author_kind import author_kind, load_owner_roles
from uk_management_bot.api.requests.elevator_fields import (
    attach_elevator,
    card_language,
    load_elevators,
    persisted_card,
)
from uk_management_bot.api.requests.schemas import (
    RequestCard, KanbanResponse, KanbanColumn,
    CreateRequestBody, CreateInspectorRequestBody, UpdateRequestBody,
    ChangeCategoryBody, CategoryChangeOut,
    CommentBody, CommentOut,
)
from uk_management_bot.services.category_change import change_category_async
from uk_management_bot.constants.categories import get_specialization_for_category
from uk_management_bot.constants.specializations import CANONICAL_SET
from uk_management_bot.services.request_analytics.period import parse_range
from uk_management_bot.utils.business_time import business_days_window
from uk_management_bot.services.request_access import can_see_internal_comments_async
from uk_management_bot.services.elevator_service import ElevatorValidationError
from uk_management_bot.database.models.user import User
from uk_management_bot.database.session import AsyncSessionLocal
from uk_management_bot.services.redis_pubsub import publish_request_event
from uk_management_bot.services.group_pool_notify import (
    notify_group_pool_claimed_detached,
)
from uk_management_bot.services.workflow_notifications import (
    dispatch_notify_intents_detached,
    notify_reassigned_away_detached,
)
from uk_management_bot.services.workflow_runner import (
    executor_in_claim_pool_async,
    run_command_async,
    RequestNotFound,
)
from uk_management_bot.utils.request_workflow import (
    Action,
    ActionCommand,
    LegacyStatusIntent,
    PrincipalRef,
    NoActiveShift,
    NotAuthorized,
    InvalidTransition,
    RepeatRejected,
    RepeatConflict,
    PayloadInvalid,
    PhotoFactsUnavailable,
    EditForbidden,
    SameExecutor,
    WorkflowError,
    TERMINAL_STATUSES,
    CANON_STATUSES,
    normalize_status,
)
from uk_management_bot.utils import constants as C
from uk_management_bot.api.rate_limit import limiter
from uk_management_bot.utils.user_names import full_name

logger = logging.getLogger(__name__)

router = APIRouter()

KANBAN_STATUSES = ["Новая", "В работе", "Закуп", "Уточнение", "Выполнена", "Исполнено", "Возвращена", "Принято", "Отменена"]

# Терминальные (финализированные) статусы — заявка заморожена для urgency-правок.
# (PR2b: статус-переходы валидирует канон ACTION_TABLE через run_command; прежняя
# матрица _REQUEST_VALID_TRANSITIONS удалена — единый источник правды в request_workflow.)
# Здесь была рукописная копия `{"Принято", "Отменена"}`; убрана в пользу канона
# (AUD5-APIFE-3 добавляет второе использование набора, и держать две копии значит
# заводить расхождение — этот класс уже давал прод-дефекты).
_TERMINAL_STATUSES = TERMINAL_STATUSES

# AUD5-APIFE-3: сколько карточек показывать в терминальной колонке. Активные
# статусы не ограничиваются вовсе — их немного по определению, и терять их
# нельзя. `count` терминальной колонки при этом остаётся НАСТОЯЩИМ (отдельный
# агрегат), поэтому клиент видит и «сколько всего», и «что показано».
TERMINAL_COLUMN_LIMIT = 100


# AUD5-APIFE-13: одна из трёх копий; карточка API отсутствие имени показывает
# как null — фолбэка здесь быть не должно.
_format_executor_name = full_name


def _make_request_card(req, exec_user=None, inbox_row=None, *, elevator=None,
                       language: str = "ru", owner_roles=None) -> RequestCard:
    """Build RequestCard from ORM Request, optionally with executor user.

    When `inbox_row` (a WebhookInbox row associated with this request) is
    provided, surface the Sprint 10 reopen-meta fields on the card.
    Sequence=1 (deployed-wire first-time default) → None — only true reopens
    (≥ 2) carry visible meta. List endpoints skip the enrichment to keep
    their query cost identical to pre-INT-120 baseline.

    `elevator` (Ф4a-1) — лифт заявки, подгруженный вызывающим batch-запросом
    (`load_elevators`), даёт `elevator_label`/`elevator_status`.
    """
    card = RequestCard.model_validate(req)
    # PR7: аутентифицированные app-потребители (Kanban/список/детали/TWA) видят
    # КАНОН-статус, включая «Возвращена» — менеджер должен отличать возврат,
    # чтобы запустить return-to-work / force-accept. Проекция в «Исполнено»
    # осталась ТОЛЬКО на публичной витрине и в InfraSafe (отдельные пути,
    # project_public_status / project_infrasafe_status). normalize_status —
    # dual-read: читает .status/.is_returned/.manager_confirmed ORM-объекта,
    # сворачивает legacy-кодировку в канон; для канон-строк — identity.
    card.status = normalize_status(req)
    card.executor_name = _format_executor_name(exec_user)
    card.author_kind = author_kind(req, owner_roles or {})
    card.specialization = get_specialization_for_category(req.category)
    if inbox_row is not None:
        alert = (inbox_row.payload or {}).get("alert", {}) or {}
        seq = alert.get("reopen_sequence")
        if isinstance(seq, int) and seq >= 2:
            card.reopen_sequence = seq
            card.reopen_chain_id = alert.get("reopen_chain_id") or None
            card.related_request_number = alert.get("related_request_number") or None
        # engineer_required_reason is independent of the seq≥2 gate — it can
        # be informational even on edge cases (no current contract path puts
        # it on seq=1, but surface it whenever present for ops audit).
        reason = alert.get("engineer_required_reason")
        if reason:
            card.engineer_required_reason = reason
        # FE-119: InfraSafe metric/infrastructure context (render-if-present).
        # metric_label gates the metric block; metric_value (numeric alerts only)
        # gates the value + working-range. LEAK_DETECTED is label-only by contract.
        metric_label = alert.get("metric_label")
        if metric_label:
            card.metric_label = metric_label
            mv = alert.get("metric_value")
            if isinstance(mv, (int, float)) and not isinstance(mv, bool):
                card.metric_value = float(mv)
                card.metric_unit = alert.get("metric_unit") or None
                nmin = alert.get("metric_normal_min")
                nmax = alert.get("metric_normal_max")
                if isinstance(nmin, (int, float)) and not isinstance(nmin, bool):
                    card.metric_normal_min = float(nmin)
                if isinstance(nmax, (int, float)) and not isinstance(nmax, bool):
                    card.metric_normal_max = float(nmax)
        infra = alert.get("infrastructure_label")
        if infra:
            card.infrastructure_label = infra
    return attach_elevator(card, elevator, language)


#: Строка примечаний с именем и телефоном звонящего (пишет колл-центр).
CALLER_NOTE_PREFIX = "Звонок:"


def _is_co_resident_view(req, user: User) -> bool:
    """Смотрит сосед по квартире: не автор и не сотрудник, работающий с заявкой."""
    if req.user_id == user.id:
        return False
    roles = get_user_roles(user)
    return not (get_action("requests.read_all").allows(roles) or get_action("requests.execute").allows(roles))


def _for_viewer(card: RequestCard, req, user: User) -> RequestCard:
    """Карточка под того, кто смотрит. Соседу по квартире не показываем, кто и с
    какого номера звонил диспетчеру: звонящий мог быть гостем или соседом, а
    до расширения видимости эту строку видели только сотрудники."""
    if not card.notes or not _is_co_resident_view(req, user):
        return card
    kept = [line for line in card.notes.splitlines() if not line.startswith(CALLER_NOTE_PREFIX)]
    return card.model_copy(update={"notes": "\n".join(kept) or None})


async def _cards(db: AsyncSession, rows, user: User) -> list[RequestCard]:
    """Карточки страницы `(Request, executor)` с лифтами одним запросом."""
    elevators = await load_elevators(db, [r for r, _ in rows])
    owner_roles = await load_owner_roles(db, [r for r, _ in rows])
    language = card_language(user)
    return [
        _for_viewer(
            _make_request_card(r, eu, elevator=elevators.get(r.elevator_id), language=language,
                               owner_roles=owner_roles), r, user)
        for r, eu in rows
    ]


async def _card(db: AsyncSession, req, exec_user, user: User) -> RequestCard:
    """Одна карточка через `_cards()`: ответы PATCH несут лифт и язык, как GET."""
    return (await _cards(db, [(req, exec_user)], user))[0]


@router.get("/kanban", response_model=KanbanResponse)
async def get_kanban(
    executor_id: Optional[int] = Query(None),
    category: Optional[str] = Query(None),
    specialization: Optional[str] = Query(
        None, max_length=200,
        description="Специализации через запятую (канон-ключи); заявка подходит, если её "
                    "категория относится к одной из них."),
    db: AsyncSession = Depends(get_db),
    # Смотреть доску — read_all (менеджер и инженер); менять — свои действия.
    user: User = Depends(require_action("requests.read_all")),
):
    """Доска заявок для менеджера, сгруппированная по статусам.

    Активные колонки полны; у терминальных («Принято», «Отменена») отдаётся
    последние `TERMINAL_COLUMN_LIMIT` карточек, а `count` показывает настоящее
    число заявок в колонке — то есть `count` может быть больше `len(requests)`.
    `specialization_counts` — рабочие заявки по специализациям без учёта фильтра
    по специализации.
    """
    specs = _validated_specializations(specialization)
    spec_categories = (await svc.categories_of_specializations(db, specs)) if specs else None
    active_rows, terminal_rows, terminal_totals = await svc.kanban_rows(
        db,
        executor_id=executor_id,
        category=category,
        terminal_limit=TERMINAL_COLUMN_LIMIT,
        spec_categories=spec_categories,
    )
    counts = await svc.active_specialization_counts(db, executor_id=executor_id, category=category)

    # Карты несут канон-статус (PR7: _make_request_card нормализует, не
    # проецирует), поэтому группируем по card.status: канон-«Возвращена»
    # попадает в одноимённую колонку, а не сворачивается в «Исполнено».
    all_cards = await _cards(db, [*active_rows, *terminal_rows], user)
    columns = []
    for st in KANBAN_STATUSES:
        st_cards = [c for c in all_cards if c.status == st]
        # Для активных колонок выборка полная, поэтому len — и есть правда.
        count = terminal_totals.get(st, len(st_cards)) if st in _TERMINAL_STATUSES else len(st_cards)
        columns.append(KanbanColumn(status=st, count=count, requests=st_cards))
    return KanbanResponse(columns=columns, specialization_counts=counts)


def _validated_specializations(raw: Optional[str]) -> frozenset[str]:
    """Специализации фильтра доски; неизвестная — 422, а не пустая доска."""
    values = frozenset(v.strip() for v in (raw or "").split(",") if v.strip())
    unknown = sorted(values - CANONICAL_SET)
    if unknown:
        raise HTTPException(status_code=422, detail=f"Unknown specialization: {', '.join(unknown)}")
    return values


def _validated_statuses(values: Optional[list[str]]) -> Optional[list[str]]:
    """Канон-статусы фильтра списка; неизвестное значение — 422, а не пустой
    ответ (опечатка клиента иначе выглядела бы как «заявок нет»)."""
    if not values:
        return None
    unknown = sorted(set(values) - set(CANON_STATUSES))
    if unknown:
        raise HTTPException(
            status_code=422,
            detail=f"Unknown status: {', '.join(unknown)}. Allowed: {', '.join(CANON_STATUSES)}",
        )
    return list(dict.fromkeys(values))


def _accepted_window(accepted_from: Optional[str], accepted_to: Optional[str]):
    """Бизнес-даты приёмки → UTC-окно; только парой, иначе 422."""
    if accepted_from is None and accepted_to is None:
        return None
    if accepted_from is None or accepted_to is None:
        raise HTTPException(status_code=422, detail="accepted_from и accepted_to — только вместе")
    try:
        first, last = parse_range(accepted_from, accepted_to)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"Некорректный период: {exc}") from exc
    return business_days_window(first, last)


@router.get("", response_model=list[RequestCard])
async def list_requests(
    status: Optional[list[str]] = Query(
        None,
        description=(
            "Фильтр по канон-статусу; повторяемый (`status=a&status=b`) — "
            "любой из перечисленных. Одиночный `status=a` — прежний контракт."
        ),
    ),
    category: Optional[str] = Query(None),
    executor_id: Optional[int] = Query(None),
    source: Optional[str] = Query(None),
    accepted_from: Optional[str] = Query(
        None, description="Принята не раньше бизнес-дня YYYY-MM-DD (вместе с accepted_to)"),
    accepted_to: Optional[str] = Query(
        None, description="Принята не позже бизнес-дня YYYY-MM-DD включительно"),
    view: Optional[svc.RequestListView] = Query(
        None,
        description=(
            "Режим просмотра, выбирает клиент; только сужает выборку: "
            "`own` — поданные мной, `assigned` — мои назначения. "
            "Без параметра — по ролям (менеджер видит всё)."
        ),
    ),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    # Server-enforced object-level scoping живёт в сервисе. `view` — сужение
    # и только (оба режима привязаны к user.id), не authz-вход: мёртвый
    # `scope` (H-3) удалён из контракта.
    rows = await svc.list_requests_rows(
        db,
        user=user,
        view=view,
        statuses=_validated_statuses(status),
        category=category,
        executor_id=executor_id,
        source=source,
        accepted_window=_accepted_window(accepted_from, accepted_to),
        limit=limit,
        offset=offset,
    )
    return await _cards(db, rows, user)


@router.get("/acceptance", response_model=list[RequestCard])
async def get_acceptance_requests(
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Requests pending acceptance: own + apartment neighbors, status=Исполнено."""
    rows = await svc.acceptance_rows(db, user=user)
    return await _cards(db, rows, user)


@router.get("/{request_number}", response_model=RequestCard)
async def get_request(
    request_number: str,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    # Access check (owner, executor, manager, apartment resident for acceptance)
    await check_request_access(request_number, db, user)

    row = await svc.request_with_executor(db, request_number)
    if not row:
        raise HTTPException(status_code=404, detail="Request not found")
    req, exec_user = row
    # INT-120 #3 — detail endpoint enriches with reopen-meta from webhook_inbox
    # (list endpoints skip this to keep their cost identical to the baseline).
    inbox_row = await svc.latest_accepted_inbox(db, request_number)
    elevators = await load_elevators(db, [req])
    return _for_viewer(_make_request_card(
        req, exec_user, inbox_row=inbox_row,
        elevator=elevators.get(req.elevator_id), language=card_language(user),
        owner_roles=await load_owner_roles(db, [req]),
    ), req, user)


@router.post("", response_model=RequestCard, status_code=201)
@limiter.limit("20/minute")
async def create_request(
    request: Request,
    body: CreateRequestBody,
    background: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_action("requests.create")),
):
    """Заявка жителя: структурный {address_type, address_id} (любой из 3 уровней).

    Принадлежность+активность проверяет resolve_request_address по матрице
    applicant (свои двор/дом/квартира). Адрес и source ставит сервер.
    """
    try:
        resolved = await resolve_request_address_async(
            db, user.id, "applicant", body.address_type, body.address_id
        )
    except AddressResolutionError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)

    try:
        persisted = await svc.persist_request(
            db,
            user_id=user.id,
            category=body.category,
            urgency=body.urgency,
            description=body.description,
            source="twa",
            resolved=resolved,
            webhook_tag="twa",
            elevator_id=body.elevator_id,
            elevator_operational=body.elevator_operational,
            # Р18: подпись лифта в теле 409 — на языке жителя, как и карточка.
            language=card_language(user),
            # A9-P2-7: уведомление о назначении — после ответа, не в запросе.
            schedule_notify=background.add_task,
        )
    except ElevatorValidationError as exc:
        raise elevator_http_error(exc)
    return persisted_card(persisted, language=card_language(user))


@router.post("/inspector", response_model=RequestCard, status_code=201)
@limiter.limit("20/minute")
async def create_inspector_request(
    request: Request,
    body: CreateInspectorRequestBody,
    background: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_action("requests.create_inspection")),
):
    """Заявка обходчика: building-only. Любой активный дом (двор активен),
    принадлежность не требуется. yard/apartment отсечены схемой (422)."""
    try:
        resolved = await resolve_request_address_async(
            db, user.id, "inspector", body.address_type, body.address_id
        )
    except AddressResolutionError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)

    try:
        persisted = await svc.persist_request(
            db,
            user_id=user.id,
            category=body.category,
            urgency=body.urgency,
            description=body.description,
            source="inspector",
            resolved=resolved,
            webhook_tag="inspector",
            elevator_id=body.elevator_id,
            elevator_operational=body.elevator_operational,
            # Р18: обходчик — персонал на объекте; запрет заявок по лифту
            # «В ремонте»/«На ТО» на него не распространяется.
            allow_under_works=True,
            language=card_language(user),
            schedule_notify=background.add_task,
        )
    except ElevatorValidationError as exc:
        raise elevator_http_error(exc)
    return persisted_card(persisted, language=card_language(user))


# Транспортный маппер (PR2b, риск #20/#43): сырые/deprecated поля схемы PATCH →
# payload канонического движка, ключ — целевой статус. resolve_command под локом
# выбирает конкретный Action; здесь только перевод имён полей. Контракт сохраняется
# до contract-фазы (PR4), затем deprecated-поля удаляются из схемы.
def _build_workflow_payload(target_status: str, updates: dict) -> dict:
    p: dict = {}
    if target_status == C.REQUEST_STATUS_PURCHASE:
        # MANAGER_PURCHASE — материалы опциональны (drag шлёт только статус).
        if updates.get("requested_materials") is not None:
            p["requested_materials"] = updates["requested_materials"]
    elif target_status == C.REQUEST_STATUS_CLARIFICATION:
        # CLARIFY_REQUEST: дашборд кладёт текст уточнения в `notes` → движок ждёт
        # `question` (обязателен, идёт в audit) + дописывает текст в notes-поле.
        text = updates.get("notes")
        if text:
            p["question"] = text
            p["notes"] = "\n\n" + text
    elif target_status == C.REQUEST_STATUS_EXECUTED:
        # EXECUTOR_COMPLETE / MANAGER_COMPLETE
        if updates.get("completion_report") is not None:
            p["completion_report"] = updates["completion_report"]
        if updates.get("no_visit_reason") is not None:
            p["no_visit_reason"] = updates["no_visit_reason"]
    elif target_status == C.REQUEST_STATUS_COMPLETED:
        # MANAGER_CONFIRM — deprecated manager_confirmation_notes → confirmation_notes.
        if updates.get("manager_confirmation_notes") is not None:
            p["confirmation_notes"] = updates["manager_confirmation_notes"]
    elif target_status == C.REQUEST_STATUS_APPROVED:
        # APPLICANT_ACCEPT (владелец → rating) | MANAGER_FORCE_ACCEPT (менеджер →
        # confirmation_notes). Поля дизъюнктны по актору; лишнее отвергнет схема.
        if updates.get("rating") is not None:
            p["rating"] = updates["rating"]
        if updates.get("manager_confirmation_notes") is not None:
            p["confirmation_notes"] = updates["manager_confirmation_notes"]
    elif target_status == C.REQUEST_STATUS_IN_PROGRESS:
        # MANAGER_ASSIGN (executor_id) | RETURN_TO_WORK (return_reason → reason) |
        # MANAGER_PURCHASE_DONE / CLARIFY_RESOLVED (без payload).
        if updates.get("executor_id") is not None:
            p["executor_id"] = updates["executor_id"]
        if updates.get("return_reason") is not None:
            p["reason"] = updates["return_reason"]
    elif target_status == C.REQUEST_STATUS_RETURNED:
        # APPLICANT_RETURN — возврат заявителем на доработку. Имя поля НЕ
        # переводится (в отличие от ветки «В работе» выше, где return_reason →
        # reason для MANAGER_RETURN_TO_WORK): движок ждёт именно `return_reason`
        # и он ОБЯЗАТЕЛЕН — без него PayloadInvalid. Ветки здесь не было вовсе,
        # поэтому возврат из TWA-приёмки не доходил до движка.
        if updates.get("return_reason") is not None:
            p["return_reason"] = updates["return_reason"]
    elif target_status == C.REQUEST_STATUS_CANCELLED:
        # CANCEL — reason опционален.
        if updates.get("return_reason") is not None:
            p["reason"] = updates["return_reason"]
    return p


# Поля, которые менеджер правит вне workflow (прямая запись в живой сессии).
# FEAT-группы: executor_id УБРАН — назначение исполнителя идёт только через
# канонический MANAGER_ASSIGN (см. трансляцию executor_id-only PATCH выше), а не
# прямым setattr в обход RequestAssignment/assignment_type/assigned_group/audit.
# `category` УБРАНА (2026-09-03): смена категории — своё действие канона
# (MANAGER_CHANGE_CATEGORY) через PATCH /{number}/category; схема PATCH её и
# раньше не пропускала (extra=forbid), ключ здесь был мёртвым.
# `description` УБРАН (A9-P3-13): схема PATCH его не пропускает (extra=forbid),
# ключ был мёртвым — как `category` выше. Понадобится правка описания — вводить
# полем схемы с лимитом, тогда же вернуть сюда (тест держит белый список ⊆ схемы).
_MANAGER_EDIT_FIELDS = {"urgency", "notes"}
# Контент-поля исполнителя без смены статуса.
_EXECUTOR_EDIT_FIELDS = {"completion_report", "requested_materials", "notes"}


@router.patch("/{request_number}/category", response_model=CategoryChangeOut)
@limiter.limit("30/minute")
async def change_request_category(
    request: Request,
    request_number: str,
    body: ChangeCategoryBody,
    background: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_action("requests.manage")),
):
    """Смена категории менеджером (решение владельца 2026-09-03).

    Канон MANAGER_CHANGE_CATEGORY: patch + комментарий в историю + аудит +
    снятие группового назначения одной транзакцией; «Новая» со сменой
    специализации — передиспетч; «В работе» — исполнитель остаётся, ответ несёт
    `executor_spec_mismatch`/`can_reassign` для кнопки «Переназначить».
    """
    principal = PrincipalRef(kind="user", user_id=user.id, source="api")
    try:
        result = await change_category_async(
            AsyncSessionLocal, request_number, principal, body.category,
            command_id=f"api:category:{request_number}")
    except RequestNotFound:
        raise HTTPException(status_code=404, detail="Request not found")
    except NotAuthorized:
        raise HTTPException(status_code=403, detail="Not permitted for this transition")
    except (InvalidTransition, RepeatRejected, RepeatConflict, PayloadInvalid) as e:
        raise HTTPException(status_code=422, detail=str(e))
    except WorkflowError as e:
        raise HTTPException(status_code=422, detail=str(e))

    if not result.no_op:
        # Карточка изменилась без смены публичного статуса (передиспетч в
        # «В работе» публикует свой status_changed сам, внутри диспетча).
        await publish_request_event("request.updated", {"number": request_number})
        if result.post_commit_intents:
            background.add_task(
                dispatch_notify_intents_detached,
                request_number, result.post_commit_intents)

    row = await svc.request_with_executor(db, request_number)
    if row is None:
        raise HTTPException(status_code=404, detail="Request not found")
    req, exec_user = row
    card = await _card(db, req, exec_user, user)
    return CategoryChangeOut(
        request=card,
        no_op=result.no_op,
        old_category=result.old_category,
        new_category=result.new_category,
        specialization_changed=result.specialization_changed,
        old_specialization=result.old_specialization,
        new_specialization=result.new_specialization,
        redispatched=result.redispatched,
        dispatch_kind=result.dispatch.kind if result.dispatch is not None else None,
        executor_id=result.executor_id,
        executor_name=card.executor_name,
        executor_spec_mismatch=result.executor_spec_mismatch,
        can_reassign=result.can_reassign,
    )


@router.patch("/{request_number}", response_model=RequestCard)
@limiter.limit("30/minute")
async def update_request(
    request: Request,
    request_number: str,
    body: UpdateRequestBody,
    background: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_action("requests.update")),
):
    updates = body.model_dump(exclude_unset=True)

    # Триггер workflow-перехода: явный status ИЛИ deprecated manager_confirmed:true
    # (старый клиент подтверждал заявку флагом → канон MANAGER_CONFIRM, target Исполнено).
    target_status = updates.get("status")
    if target_status is None and updates.get("manager_confirmed") is True:
        target_status = C.REQUEST_STATUS_COMPLETED

    # FEAT-группы: назначение исполнителя через API без status (фронт
    # AssignRequestModal шлёт PATCH {executor_id}) — раньше прямой setattr в обход
    # workflow/assignment/audit. Теперь транслируем в канонический MANAGER_ASSIGN
    # {executor_id} (Новая/В работе → В работе): individual-назначение + синхрон
    # legacy-полей + отмена прошлого active-назначения + audit/outbox в одной tx.
    assign_executor_id = None
    if (target_status is None and "status" not in updates
            and updates.get("executor_id") is not None):
        assign_executor_id = updates["executor_id"]

    # FEAT-группы (followup #2): дашборд «Назначить дежурному» (transition В работе
    # + assign_to_duty) → назначить на ГРУППУ по специализации категории. Спец
    # резолвит сервер (единый источник CATEGORY_TO_SPECIALIZATION). Нет маппинга
    # категории → fallback на status-only переход (прежнее поведение «менеджер берёт»).
    duty_group_spec = None
    duty_category = None
    if target_status == C.REQUEST_STATUS_IN_PROGRESS and updates.get("assign_to_duty"):
        # Роль проверяется ЗДЕСЬ, а не только внутри run_command: эндпоинт открыт
        # и жителю/исполнителю, а ниже стоят обращения к БД и отказ 409 «нет
        # дежурного». Без этого гейта житель различал бы по коду ответа
        # (409/403/404) существование чужой заявки, её специализацию и
        # укомплектованность смен — оракул на чужие данные.
        if not has_action_roles(user, "requests.manage"):
            raise HTTPException(
                status_code=403, detail="Not permitted for this transition")
        from uk_management_bot.constants.categories import get_specialization_for_category
        duty_category = await svc.category_of(db, request_number)
        if duty_category:
            duty_group_spec = get_specialization_for_category(duty_category)

    # ═══════════════════ WORKFLOW-переход → единый canonical-writer ═══════════════════
    if target_status is not None or assign_executor_id is not None:
        # A14-02: без доступа к заявке — единый 403 ДО движка. Его отказ
        # («no action maps 'В работе' -> …») называл текущий статус, и житель
        # по номеру (они идут подряд) узнавал статус любой чужой заявки.
        # expunge: карточку ниже читает эта же сессия уже после коммита
        # run_command в другой — объект из identity map отдал бы старый статус.
        db.expunge(await check_request_access(request_number, db, user))
        if updates.get("no_visit_reason") is not None:
            # «Решено без выезда» (И4): только закрытие и только по действию
            # каталога. Канон дополнительно отвергнет поле у команды мастера.
            if target_status != C.REQUEST_STATUS_EXECUTED:
                raise HTTPException(
                    status_code=422, detail="no_visit_reason requires status 'Выполнена'")
            if not has_action_roles(user, "requests.complete_no_visit"):
                raise HTTPException(
                    status_code=403, detail="Not permitted for this transition")
        # Комбинированный PATCH (переход + edit) запрещён: атомарность гарантируется
        # только внутри run_command, urgency туда не входит (план, риск #28).
        if "urgency" in updates:
            raise HTTPException(
                status_code=422,
                detail="Cannot combine a status transition with an urgency edit",
            )
        principal = PrincipalRef(kind="user", user_id=user.id, source="api")
        if assign_executor_id is not None:
            command = ActionCommand(
                command_id=f"api:{request_number}:assign",
                action=Action.MANAGER_ASSIGN,
                payload={"executor_id": assign_executor_id},
            )
        elif duty_group_spec is not None:
            # Инвариант «В работе ⟺ есть исполнитель» (решение владельца
            # 2026-08-17): кнопка «Дежурный» назначает КОНКРЕТНОГО дежурного —
            # того же, кого выбрал бы авто-менеджер. Раньше она ставила
            # групповое назначение и уводила заявку в «В работе» без человека:
            # если никто не брал, заявка висела ничьей.
            import asyncio

            from uk_management_bot.services.dispatch import pick_assignee_id
            from uk_management_bot.utils.categories import is_engineering_category

            # Исключаем ТЕКУЩЕГО исполнителя: при переназначении «дежурному»
            # подбор иначе резолвит того же человека — его туда и поставил
            # авто-диспетчер, — и кнопка не делает ничего. Паритет с бот-путём
            # (handlers/admin/reassignment._resolve_duty).
            current_executor_id = await svc.executor_id_of(db, request_number)
            # «Инженерный разбор» — инженеру (pick_assignee_id), не разнорабочему.
            duty_executor_id = await asyncio.to_thread(
                pick_assignee_id, duty_category, None,
                frozenset({current_executor_id}) if current_executor_id else frozenset())
            if duty_executor_id is None:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        "Нет инженера для «Инженерного разбора». "
                        "Назначьте конкретного исполнителя."
                        if is_engineering_category(duty_category) else
                        "Нет дежурного исполнителя со специализацией "
                        f"'{duty_group_spec}' на смене прямо сейчас. "
                        "Назначьте конкретного исполнителя или дождитесь смены."
                    ),
                )
            command = ActionCommand(
                command_id=f"api:{request_number}:assign-duty",
                action=Action.MANAGER_ASSIGN,
                payload={"executor_id": duty_executor_id},
            )
        else:
            command = LegacyStatusIntent(
                command_id=f"api:{request_number}:{target_status}",
                target_status=target_status,
                payload=_build_workflow_payload(target_status, updates),
            )
        from uk_management_bot.services.request_materials import posting as materials_posting
        try:
            if target_status == C.REQUEST_STATUS_EXECUTED and isinstance(command, LegacyStatusIntent):
                command = await materials_posting.with_posting(
                    AsyncSessionLocal, request_number, principal, command, user)
            outcome = await run_command_async(
                AsyncSessionLocal, request_number, principal, command
            )
        except materials_posting.PostingRefused as exc:
            raise HTTPException(status_code=exc.http_status, detail=exc.public_detail())
        except RequestNotFound:
            raise HTTPException(status_code=404, detail="Request not found")
        except NoActiveShift:
            raise HTTPException(status_code=403, detail="no_active_shift")
        except NotAuthorized:
            raise HTTPException(status_code=403, detail="Not permitted for this transition")
        except (InvalidTransition, RepeatRejected, RepeatConflict,
                PayloadInvalid, EditForbidden) as e:
            raise HTTPException(status_code=422, detail=str(e))
        except SameExecutor:
            # BUG-180: заявка уже назначена этому исполнителю (в т.ч. гонка
            # двух менеджеров). Конфликт состояния, а не битый запрос → 409.
            raise HTTPException(
                status_code=409,
                detail="Заявка уже назначена этому исполнителю")
        except PhotoFactsUnavailable:
            # Правило фото включено, а media-service не ответил: это сбой
            # зависимости (повторить позже), а не ошибка запроса.
            raise HTTPException(status_code=503, detail="media_unavailable")
        except WorkflowError as e:
            raise HTTPException(status_code=422, detail=str(e))

        # Webhook + audit уже эмитированы внутри транзакции run_command. Здесь —
        # best-effort realtime для канбана (intent emit'ится лишь при смене
        # внешней проекции; flag-only без смены проекции событий не даёт) и
        # адресные уведомления в Telegram.
        for ev in outcome.post_commit_intents:
            if ev.kind == "realtime":
                await publish_request_event("request.status_changed", {
                    "number": request_number,
                    # Канал канбана — app-аудитория (PR7): канон-статус, как в карточке.
                    "old_status": normalize_status(outcome.old_state),
                    "new_status": ev.data.get("status"),
                })
        # `notify` раньше здесь молча выбрасывался: движок его выпускал, а
        # исполнял только бот и только внутри своего хендлера — поэтому переход,
        # сделанный из дашборда, никого не уведомлял (прод-жалоба про уточнение).
        # Диспетчер сам решает, о чём молчать, и не бросает. Текст уточнения
        # (AUD6-P1-6): дашборд кладёт его в `notes` — с ним CLARIFY_REQUEST
        # уходит богатым шаблоном (вопрос менеджера доезжает до жителя), без
        # него — генерическим; диспетчер применяет его только к clarify.
        # AUD6-P2-02: отправка — в BackgroundTasks (образец —
        # api/shifts/executor_router.py): inline она держала request-scoped
        # сессию idle-in-transaction на всё время Telegram-таймаутов; detached-
        # вариант открывает собственную короткую сессию уже после ответа.
        # BUG-181/182: переназначение распознаётся по факту из outcome (оба
        # executor_id есть и они разные ⟺ переназначение) — интенты этого не
        # несут. Признак выбирает жителю текст «работы продолжит другой
        # исполнитель» вместо повторного «принята в работу» (BUG-182) и
        # включает old-notice снятому исполнителю (BUG-181: получатель —
        # человек из old_state, которого в заявке уже нет, матрица его не
        # покрывает).
        old_executor = getattr(outcome.old_state, "executor_id", None)
        new_executor = getattr(outcome.new_state, "executor_id", None)
        is_reassign = (old_executor is not None and new_executor is not None
                       and old_executor != new_executor)
        background.add_task(
            dispatch_notify_intents_detached,
            request_number, outcome.post_commit_intents,
            updates.get("notes"), reassigned=is_reassign,
        )
        if is_reassign:
            background.add_task(
                notify_reassigned_away_detached, request_number, old_executor)

        # Свежая карточка из живой сессии (run_command коммитнул в своей сессии и
        # закрыл её; READ COMMITTED → новый SELECT видит коммит).
        row = await svc.request_with_executor(db, request_number)
        # APIFE-9: заявку могли конкурентно удалить между коммитом команды и этим
        # SELECT — распаковка None дала бы TypeError → 500. Отдаём честный 404.
        if row is None:
            raise HTTPException(status_code=404, detail="Request not found")
        req, exec_user = row
        return await _card(db, req, exec_user, user)

    # ═══════════════════ EDIT-ветка (без смены статуса) ═══════════════════
    req = await svc.request_for_update(db, request_number)
    if not req:
        raise HTTPException(status_code=404, detail="Request not found")

    # Ветка определяется правами: «управляет заявками» правит любую, иначе —
    # исполнитель свою назначенную, иначе автор — оценку своей.
    manages = has_action_roles(user, "requests.manage")

    # ── Executor path: контент-поля своей заявки ──
    if has_action_roles(user, "requests.execute") and not manages:
        assignments = await svc.assignments_for(db, request_number)
        if not is_assigned_executor(req, user, assignments):
            raise HTTPException(status_code=403, detail="Not assigned to this request")
        for field in list(updates.keys()):
            if field not in _EXECUTOR_EDIT_FIELDS:
                del updates[field]

    # ── Applicant path: владелец правит только rating своей заявки ──
    elif has_action_roles(user, "requests.own") and not manages:
        if req.user_id != user.id:
            raise HTTPException(status_code=403, detail="Cannot update another user's request")
        if not set(updates.keys()).issubset({"rating"}):
            raise HTTPException(status_code=403, detail="Applicants can only update status and rating")
        # A9-P3-13: оценка — часть приёмки (APPLICANT_ACCEPT), у заявки нет
        # поля `rating`; одиночный {"rating"} раньше падал AttributeError → 500.
        if "rating" in updates:
            raise HTTPException(
                status_code=422,
                detail="rating is accepted only together with status 'Принято' (acceptance)",
            )

    # ── Manager path: только не-workflow поля (deprecated workflow-поля дропаем —
    # их место в status-переходе через layer, не прямой записью) ──
    elif manages:
        for field in list(updates.keys()):
            if field not in _MANAGER_EDIT_FIELDS:
                del updates[field]

    # IDOR-ревью 2026-11-07: `requests.update`, выданное в админке роли без
    # исполнения/авторства/управления, — не право править любую заявку.
    else:
        raise HTTPException(status_code=403, detail="Not permitted to edit this request")

    # Terminal-guard на ВСЕ поля edit-ветки (A9-P3-13; раньше — только urgency):
    # финализированная заявка заморожена — исполнитель не дописывает отчёт/
    # материалы закрытой заявке, менеджер не правит заметки задним числом.
    if updates and normalize_status(req) in _TERMINAL_STATUSES:
        raise HTTPException(
            status_code=422,
            detail="Cannot edit a finalized request",
        )

    changed = await svc.apply_request_edits(db, req, updates, actor=user)

    # Реалтайм для канбана при реальном изменении поля.
    if changed:
        await publish_request_event("request.updated", {"number": request_number})

    # Карточка — как у GET (A9-P3-13): с исполнителем и лифтом; канон-статус
    # (PR7) — edit-путь может вернуть возвращённую заявку, менеджер видит «Возвращена».
    row = await svc.request_with_executor(db, request_number)
    if row is None:
        raise HTTPException(status_code=404, detail="Request not found")
    req, exec_user = row
    return await _card(db, req, exec_user, user)


async def _can_see_request(db: AsyncSession, request_number: str, user: User) -> bool:
    """Есть ли у пользователя доступ к заявке (канон `check_request_access`).

    404 несуществующей заявки пробрасывается. Объект снимается с сессии: её же
    потом читают уже после коммита команды в другой сессии.
    """
    try:
        db.expunge(await check_request_access(request_number, db, user))
    except HTTPException as denied:
        if denied.status_code != 403:
            raise
        return False
    return True


@router.post("/{request_number}/claim", response_model=RequestCard)
@limiter.limit("30/minute")
async def claim_request(
    request: Request,
    request_number: str,
    background: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_action("requests.execute")),
):
    """Исполнитель берёт заявку из группового пула (канон EXECUTOR_CLAIM).

    Паритет с ботом (`claim_request_`): status-based PATCH «В работе» во взятие
    НЕ резолвится (planner `_STATUS_RESOLVE_EXCLUDE`), поэтому TWA нужна явная
    команда. Все правила (роль, смена, специализация группы, unclaimed) — в
    предикате `_executor_can_claim`; здесь только маппинг исходов в HTTP:
    200 — карточка; 409 `already_claimed` — заявку уже взял другой;
    403 `not_eligible` — не на смене / не та группа; 409 — статус не позволяет.
    """
    principal = PrincipalRef(kind="user", user_id=user.id, source="api")
    command = ActionCommand(
        command_id=f"api:{request_number}:claim",
        action=Action.EXECUTOR_CLAIM,
        payload={},
    )
    try:
        outcome = await run_command_async(
            AsyncSessionLocal, request_number, principal, command)
    except RequestNotFound:
        raise HTTPException(status_code=404, detail="Request not found")
    except NotAuthorized:
        # Предикат не различает «уже взята» и «нельзя брать». Различаем только
        # для тех, кто сам в пуле этой заявки (смена + специализация группы):
        # остальным — единый 403 без чтения executor_id, иначе любой
        # исполнитель узнавал бы по номеру, занята ли чужая заявка.
        if not await executor_in_claim_pool_async(
                AsyncSessionLocal, request_number, principal):
            raise HTTPException(status_code=403, detail="not_eligible")
        # Двойной тап взявшего — не ошибка, отдаём карточку.
        taken_by = await svc.executor_id_of(db, request_number)
        if taken_by is None:
            raise HTTPException(status_code=403, detail="not_eligible")
        if taken_by != user.id:
            raise HTTPException(status_code=409, detail="already_claimed")
        outcome = None
    except (InvalidTransition, RepeatRejected, RepeatConflict, WorkflowError) as e:
        # A14-02: текст движка называет статус («not allowed from 'Принято'») —
        # его получает только тот, кто заявку и так видит; остальным тот же
        # `not_eligible`, что и на заявке в берущемся статусе.
        if not await _can_see_request(db, request_number, user):
            raise HTTPException(status_code=403, detail="not_eligible")
        conflict = isinstance(e, (InvalidTransition, RepeatRejected, RepeatConflict))
        raise HTTPException(status_code=409 if conflict else 422, detail=str(e))

    if outcome is not None:
        for ev in outcome.post_commit_intents:
            if ev.kind == "realtime":
                await publish_request_event("request.status_changed", {
                    "number": request_number,
                    "old_status": normalize_status(outcome.old_state),
                    "new_status": ev.data.get("status"),
                })
        background.add_task(
            dispatch_notify_intents_detached,
            request_number, outcome.post_commit_intents)
        # Паритет с ботом: остальным дежурным группы — «заявку взял X».
        background.add_task(
            notify_group_pool_claimed_detached, request_number, user.id)

    row = await svc.request_with_executor(db, request_number)
    if row is None:
        raise HTTPException(status_code=404, detail="Request not found")
    req, exec_user = row
    return await _card(db, req, exec_user, user)


@router.get("/{request_number}/comments", response_model=list[CommentOut])
@limiter.limit("120/minute")
async def get_comments(
    request: Request,
    request_number: str,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    # Access check (owner, executor, manager, apartment resident for acceptance)
    req = await check_request_access(request_number, db, user)

    # Внутренние записи (смена категории, «Проблема») — сотрудникам заявки:
    # менеджеру/админу и исполнителю ЭТОЙ заявки; житель их не видит.
    include_internal = (
        has_action_roles(user, "requests.internal_comments")
        or await can_see_internal_comments_async(db, user, req)
    )

    return await svc.comments_for(
        db, request_number=request_number, include_internal=include_internal
    )


@router.post("/{request_number}/comments", response_model=CommentOut, status_code=201)
# A10-API-04: комментарий до 2000 символов без лимита — заявку можно было
# завалить тысячами записей; порог как у PATCH карточки.
@limiter.limit("30/minute")
async def add_comment(
    request: Request,
    request_number: str,
    body: CommentBody,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    # Access check
    await check_request_access(request_number, db, user)

    # Only managers can create internal comments
    if body.is_internal:
        if not has_action_roles(user, "requests.internal_comments"):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only managers can create internal comments")

    return await svc.create_comment(
        db,
        request_number=request_number,
        user_id=user.id,
        text=body.text,
        is_internal=body.is_internal,
    )


@router.post(
    "/{request_number}/remind-applicant",
    dependencies=[Depends(require_action("requests.manage"))],
)
@limiter.limit("10/minute")
async def remind_applicant(
    request: Request,
    request_number: str,
    db: AsyncSession = Depends(get_db),
):
    """Send a Telegram reminder to the applicant to accept a completed request."""
    # A9-P2-8(a): отправка — через общий `api/telegram_send` и ПОСЛЕ закрытия
    # сессии запроса (раньше aiogram-вызов шёл при открытой транзакции, а 403
    # «житель заблокировал бота» превращался в 500). Вердикт доставки → ответ
    # менеджеру той же точкой, что у запроса номера (`raise_unless_delivered`):
    # blocked/no_chat → 409 с объяснением, прочий отказ Telegram → 502.
    from uk_management_bot.api import telegram_send
    from uk_management_bot.api.users.phone_request import raise_unless_delivered

    req = await svc.request_by_number(db, request_number)
    if not req:
        raise HTTPException(status_code=404, detail="Request not found")
    if req.status != "Исполнено":
        raise HTTPException(status_code=422, detail="Request must be in 'Исполнено' status")

    applicant = await svc.user_by_id(db, req.user_id)
    if not applicant or not getattr(applicant, "telegram_id", None):
        raise HTTPException(status_code=404, detail="Applicant has no Telegram account")

    chat_id = applicant.telegram_id
    text = (
        f"🔔 <b>Напоминание о приёмке</b>\n\n"
        f"Заявка <code>{html.escape(req.request_number)}</code> — "
        f"<b>{html.escape(req.category or '')}</b>\n"
        f"выполнена и ожидает вашей приёмки.\n\n"
        f"Пожалуйста, проверьте выполненную работу и подтвердите через приложение."
    )
    # Только чтение — закрыть сессию (соединение в пул) до сетевого вызова.
    await db.close()

    # 403 → users.bot_blocked_at пишет модуль отправки своей короткой сессией.
    result = await telegram_send.send_message(chat_id, text, parse_mode="HTML")
    raise_unless_delivered(result.status)
    return {"ok": True}
