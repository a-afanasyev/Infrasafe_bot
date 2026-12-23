"""FIX-007 Phase 2 — InfraSafe alert → UK request handler.

Turns an inbound `alert.created` webhook into a UK request: resolves the
building by external_id, maps type/severity, creates the request, emits
`request.created` back to InfraSafe (so it can link event_id ↔ request_number),
and records the event in `webhook_inbox` for durable dedup + audit.
"""
import logging
from dataclasses import dataclass

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from uk_management_bot.services.inbound_webhooks.mappings import (
    DEFAULT_CATEGORY,
    DEFAULT_URGENCY,
    ENGINEER_REQUIRED_CATEGORY,
    ENGINEER_REQUIRED_URGENCY,
    SEVERITY_TO_URGENCY,
    TYPE_TO_CATEGORY,
)
from uk_management_bot.services.inbound_webhooks.schemas import AlertBlock, InfrasafeAlertIn
from uk_management_bot.utils.constants import normalize_urgency
from uk_management_bot.config.settings import settings
from uk_management_bot.database.models.building import Building
from uk_management_bot.database.models.request import Request
from uk_management_bot.database.models.user import User
from uk_management_bot.database.models.webhook_inbox import WebhookInbox
from uk_management_bot.services.elevator_service import (
    ElevatorValidationError,
    RequestElevator,
    resolve_request_elevator_async,
)
from uk_management_bot.services.reconciliation import _expected_external_id
from uk_management_bot.services.webhook_sender import queue_webhook

logger = logging.getLogger(__name__)

REQUEST_WEBHOOK_ENDPOINT = "/api/webhooks/uk/request"

# Event types that materialise an UK request. Anything else → no-op (B1).
REQUEST_CREATING_EVENTS = frozenset({"alert.created", "alert.engineer_required"})


@dataclass(frozen=True)
class InboundResult:
    """Outcome of handling one inbound webhook. `status` is the HTTP code."""
    status: int
    body: dict


def _duplicate(existing: WebhookInbox | None) -> InboundResult:
    return InboundResult(409, {
        "detail": "duplicate event",
        "request_number": existing.request_number if existing else None,
    })


async def handle_infrasafe_alert(
    db: AsyncSession, payload: InfrasafeAlertIn, source_ip: str,
    *, schedule_notify=None,
) -> InboundResult:
    """Process one inbound InfraSafe webhook. See module docstring for the flow."""
    # Дубль — только записанное событие (UNIQUE webhook_inbox.event_id). Метка в Redis
    # ставилась ДО записи: первая попытка падала с 500, а повтор получал 409, и
    # InfraSafe считал алерт доставленным без заявки (A15-09).
    existing = await db.scalar(
        select(WebhookInbox).where(WebhookInbox.event_id == payload.event_id)
    )
    if existing is not None:
        return _duplicate(existing)

    # Non-request-creating events — record and no-op (contract B1).
    if payload.event not in REQUEST_CREATING_EVENTS:
        db.add(WebhookInbox(
            event_id=payload.event_id, event=payload.event, source_ip=source_ip,
            payload=payload.model_dump(), outcome="ignored",
        ))
        try:
            await db.commit()
        except IntegrityError:  # параллельная доставка того же события успела раньше
            await db.rollback()
            return _duplicate(None)
        logger.info("inbound alert ignored: event=%s event_id=%s", payload.event, payload.event_id)
        return InboundResult(202, {"status": "ignored", "event": payload.event})

    # Validate the alert block.
    try:
        alert = AlertBlock.model_validate(payload.alert)
    except ValidationError as exc:
        logger.warning("inbound alert: invalid alert block (event_id=%s): %s",
                        payload.event_id, exc)
        return InboundResult(422, {"detail": "invalid alert payload"})

    # Resolve the building by external_id (full-scan + compute).
    building = await _resolve_building(db, alert.external_id)
    if building is None:
        logger.warning("inbound alert: unknown building external_id=%s (event_id=%s)",
                        alert.external_id, payload.event_id)
        return InboundResult(422, {"detail": "unknown building external_id"})

    # Sprint 10 / INT-120 — base category/urgency depend on event_type:
    #   alert.created          → TYPE_TO_CATEGORY + SEVERITY_TO_URGENCY
    #   alert.engineer_required → hardcoded engineering-queue routing
    #                             (chain hit max_reopens_per_24h, spec §2.4)
    if payload.event == "alert.engineer_required":
        category = ENGINEER_REQUIRED_CATEGORY
        urgency = ENGINEER_REQUIRED_URGENCY
    else:
        category = TYPE_TO_CATEGORY.get(alert.type, DEFAULT_CATEGORY)
        urgency = SEVERITY_TO_URGENCY.get(alert.severity, DEFAULT_URGENCY)
        # Sprint 10: per-rule urgency bump on reopens. When InfraSafe sends
        # `uk_urgency_override`, it has authoritatively walked the ladder
        # (Обычная → Средняя → Срочная → Критическая) — UK trusts the value
        # if it's a known ladder entry, else logs and falls back to severity
        # mapping. Spec §2.2 says UK *SHOULD* (not MUST) use the override —
        # graceful fallback keeps the request creatable on contract drift.
        if alert.uk_urgency_override is not None:
            # TASK 17: канон — ключи; на переходный период принимаем И ключ, И
            # legacy-рус (партнёр мигрирует на ключи). normalize_urgency вернёт
            # ключ для известного значения, иначе None → fallback на severity.
            override_key = normalize_urgency(alert.uk_urgency_override)
            if override_key is not None:
                urgency = override_key
            else:
                logger.warning(
                    "inbound alert: uk_urgency_override=%r outside canonical "
                    "ladder, falling back to severity mapping (event_id=%s)",
                    alert.uk_urgency_override, payload.event_id,
                )
    if payload.event == "alert.engineer_required":
        # Эскалация — всегда «Инженерный разбор» (её ведёт инженер): override
        # партнёра увёл бы её в обычную категорию к тому, чей ремонт не помог.
        if alert.uk_category_override:
            logger.info(
                "inbound alert: uk_category_override=%r ignored for "
                "alert.engineer_required (event_id=%s)",
                alert.uk_category_override, payload.event_id,
            )
    else:
        category = _apply_category_override(category, alert.uk_category_override,
                                            payload.event_id)
    # Sprint 10 / INT-120: reopen-marker. Deployed wire sends `reopen_sequence=1`
    # for first-time alerts (per alertForwarder.js:222 `|| 1` default); we only
    # prefix when ≥ 2 — that's the actual reopen signal.
    description = alert.message
    if alert.reopen_sequence is not None and alert.reopen_sequence >= 2:
        description = f"Повторное обращение №{alert.reopen_sequence}. {alert.message}"

    # Модуль «Лифты» (Р11/Р14): категория «лифт» обязана резолвиться в лифт дома.
    try:
        binding = await _resolve_alert_elevator(
            db, category=category, uk_elevator_id=alert.uk_elevator_id, building_id=building.id,
        )
    except ElevatorValidationError as exc:
        return await _reject_elevator(db, payload, source_ip, error=str(exc))

    try:
        system_user_id = await _system_user_id(db)
    except RuntimeError as exc:
        logger.error("inbound alert: %s (event_id=%s)", exc, payload.event_id)
        return InboundResult(503, {"detail": "webhook receiver not configured"})

    # Create request + emit request.created + record inbox — one transaction.
    request_number = await _create_request(
        db, user_id=system_user_id, category=category, urgency=urgency,
        description=description, address=building.address, building_id=building.id,
        elevator_id=binding.elevator_id, elevator_operational=binding.elevator_operational,
    )
    await queue_webhook(db, "request.created", REQUEST_WEBHOOK_ENDPOINT, {
        "request_number": request_number,
        "category": category,
        "status": "Новая",
        "urgency": urgency,
        "description": description,
        "address": building.address,
        "apartment_id": None,
        "source_event_id": payload.event_id,
    })
    db.add(WebhookInbox(
        event_id=payload.event_id, event=payload.event, source_ip=source_ip,
        payload=payload.model_dump(), outcome="accepted", request_number=request_number,
    ))
    try:
        await db.commit()
    except IntegrityError:
        # A concurrent delivery of the same event_id won the race on the
        # webhook_inbox unique index. Re-read and report it as a duplicate.
        await db.rollback()
        existing = await db.scalar(
            select(WebhookInbox).where(WebhookInbox.event_id == payload.event_id)
        )
        return _duplicate(existing)

    logger.info("inbound alert accepted: event_id=%s → request %s (building %s)",
                payload.event_id, request_number, building.id)
    await _after_accept(request_number, category, schedule_notify)
    if (alert.reopen_sequence or 0) >= 2 and payload.event != "alert.engineer_required":
        # Авария вернулась — повод инженеру присмотреться (эскалация — сама по
        # себе заявка ему, отдельное сообщение не нужно). После ответа партнёру.
        _schedule(schedule_notify, _notify_reopened, request_number,
                  alert.reopen_sequence, building.address)
    return InboundResult(202, {"status": "accepted", "request_number": request_number})


async def _after_accept(request_number: str, category: str, schedule_notify=None) -> None:
    """После durable-commit, best-effort (ответ вебхуку не роняет): карточка в
    живой канбан и «Инженерный разбор» — сразу инженеру. Упавший здесь dispatch
    подберёт сверка `engineering_reconcile`."""
    from uk_management_bot.services.dispatch import auto_dispatch_new_request_async
    from uk_management_bot.services.redis_pubsub import publish_request_event
    from uk_management_bot.utils.categories import is_engineering_category

    try:
        # Канбан на событие перечитывает доску — карточка в payload не нужна.
        await publish_request_event("request.created", {"number": request_number})
    except Exception as exc:  # noqa: BLE001 — realtime best-effort
        logger.warning("inbound alert: realtime %s skipped: %s", request_number, exc)
    if is_engineering_category(category):
        try:
            await auto_dispatch_new_request_async(
                request_number, category, schedule_notify=schedule_notify)
        except Exception as exc:  # noqa: BLE001 — страховка: сверка
            logger.warning("inbound alert: dispatch %s failed: %s", request_number, exc)


_BACKGROUND: set = set()  # сильные ссылки: иначе GC может собрать задачу до конца


def _schedule(schedule_notify, fn, *args) -> None:
    if schedule_notify is not None:
        schedule_notify(fn, *args)
    else:  # вызов без BackgroundTasks (тесты, внутренние пути) — фоном
        import asyncio

        task = asyncio.get_running_loop().create_task(fn(*args))
        _BACKGROUND.add(task)
        task.add_done_callback(_BACKGROUND.discard)


async def _notify_reopened(request_number: str, sequence: int, address: str) -> None:
    import html

    from uk_management_bot.database.session import AsyncSessionLocal
    from uk_management_bot.services.action_notify import notify_action_holders

    if AsyncSessionLocal is None:  # sqlite dev-режим без async-движка
        return
    try:
        await notify_action_holders(
            AsyncSessionLocal, "requests.engineering", "engineering.reopened",
            request_number=request_number, sequence=sequence, address=html.escape(address or ""))
    except Exception as exc:  # noqa: BLE001 — уведомление best-effort
        logger.warning("inbound alert: reopen notice %s skipped: %s", request_number, exc)


async def _resolve_building(db: AsyncSession, external_id: str) -> Building | None:
    """Find the active building (with active parent yard) whose deterministic
    external_id matches.

    UK does not store external_id — it computes it (see _expected_external_id).
    Full-scan is fine: the building set is small. Активность родительского двора
    обязательна (план «Обходчик», R50): активный дом в неактивном дворе — отказ,
    как и для inspector/applicant-путей.
    """
    from uk_management_bot.database.models.yard import Yard

    buildings = (
        await db.execute(
            select(Building)
            .join(Yard, Yard.id == Building.yard_id)
            .where(Building.is_active.is_(True), Yard.is_active.is_(True))
        )
    ).scalars().all()
    for building in buildings:
        if _expected_external_id(building.id) == external_id:
            return building
    return None


async def _system_user_id(db: AsyncSession) -> int:
    """Resolve the seeded InfraSafe system user (migration 009)."""
    user_id = await db.scalar(
        select(User.id).where(
            User.telegram_id == settings.INFRASAFE_SYSTEM_USER_TELEGRAM_ID
        )
    )
    if user_id is None:
        raise RuntimeError(
            "InfraSafe system user not found — apply migration 009_seed_infrasafe_system_user"
        )
    return user_id


async def _resolve_alert_elevator(
    db: AsyncSession, *, category: str, uk_elevator_id: int | None, building_id: int,
) -> RequestElevator:
    """Р11 для InfraSafe: категория сравнивается по канон-ключу (override
    хранится как прислали — RU-лейбл «Лифт» тоже «лифт»); лифт обязан быть
    пригодным и принадлежать дому `external_id`. Присланный лифт означает
    неисправность → `elevator_operational=False`. Флаг выключен → NULL-ы.

    Р18 запрет здесь НЕ применяется (`allow_under_works=True`): машинный алерт
    терять нельзя — лифт может уже стоять «В ремонте», а датчик сообщает о новом
    событии в кабине.
    """
    from uk_management_bot.utils.categories import resolve_category_key

    operational = False if uk_elevator_id is not None else None
    return await resolve_request_elevator_async(
        db, category=resolve_category_key(category), elevator_id=uk_elevator_id,
        elevator_operational=operational, enabled=settings.ELEVATORS_ENABLED,
        building_id=building_id, allow_under_works=True,
    )


async def _reject_elevator(
    db: AsyncSession, payload: InfrasafeAlertIn, source_ip: str, *, error: str,
) -> InboundResult:
    """422 + `webhook_inbox(outcome="rejected", error=…)` — аудит отказа по лифту.

    Строка inbox занимает `event_id` навсегда (UNIQUE): повтор того же события
    получит 409 duplicate, а не второй шанс — партнёру нужно прислать исправленный
    алерт с НОВЫМ event_id (тот же контракт, что у accepted/ignored).
    Гонка с параллельной доставкой того же event_id — откат и тот же 422:
    строку аудита уже записал конкурент.
    """
    db.add(WebhookInbox(
        event_id=payload.event_id, event=payload.event, source_ip=source_ip,
        payload=payload.model_dump(), outcome="rejected", error=f"elevator: {error}",
    ))
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
    logger.warning("inbound alert rejected: elevator binding invalid (event_id=%s): %s",
                   payload.event_id, error)
    return InboundResult(422, {"detail": "elevator category requires a valid uk_elevator_id"})


async def _create_request(
    db: AsyncSession, *, user_id: int, category: str, urgency: str,
    description: str, address: str, building_id: int,
    elevator_id: int | None = None, elevator_operational: bool | None = None,
) -> str:
    """Insert a building-level request. Retries once on request_number collision.

    План «Обходчик»: пишем структурный building_id + address_type='building'
    (раньше InfraSafe-заявка несла только текстовый address с apartment_id=NULL).
    Лифт (Ф4a-1): значения уже проверены `_resolve_alert_elevator`.
    """
    # PR5: атомарный счётчик дня вместо COUNT(*)+1 (переиспользовал номер
    # после удаления строки). Retry сохранён как defense-in-depth.
    from uk_management_bot.services.request_number_service import RequestNumberService
    for attempt in range(2):
        request_number = await RequestNumberService.next_number_async(db)
        req = Request(
            request_number=request_number, user_id=user_id, category=category,
            urgency=urgency, description=description, address=address,
            apartment_id=None, building_id=building_id, address_type="building",
            status="Новая", source="infrasafe", media_files=[],
            elevator_id=elevator_id, elevator_operational=elevator_operational,
        )
        try:
            # SAVEPOINT: a request_number collision rolls back only this insert,
            # leaving the caller's transaction (and loaded ORM objects) intact.
            async with db.begin_nested():
                db.add(req)
            return request_number
        except IntegrityError:
            if attempt == 1:
                raise
    raise RuntimeError("unreachable")


def _apply_category_override(derived: str, override: str | None, event_id: str) -> str:
    """`uk_category_override` (InfraSafe PR #56): заменяет derived-категорию
    (TYPE_TO_CATEGORY или engineer-required hardcode) — InfraSafe владеет
    переходами цепочки. Решение владельца 2026-09-03: override принимается,
    только если резолвится в канон категорий (`resolve_category_key` ∈
    CANONICAL_CATEGORY_KEYS); произвольная строка раньше ложилась в
    `requests.category` как есть и ломала диспетч/аналитику.

    Хранится КАК ПРИСЛАЛИ (без конвертации в EN-ключ): outbound
    `request.created` по контракту отдаёт русскую категорию
    (docs/integrations/UK-WEBHOOK-SENDER-SERVICE-TZ.md §3.5.1) — pass-through
    держит контракт неизменным для партнёра, который шлёт RU-лейблы.
    Пустой/невалидный override → derived (SHOULD-not-MUST, как у urgency).
    """
    if override is None:
        return derived
    normalized = override.strip()
    if not normalized:
        logger.warning(
            "inbound alert: uk_category_override is blank, "
            "falling back to derived category (event_id=%s)", event_id,
        )
        return derived
    from uk_management_bot.utils.categories import (
        CANONICAL_CATEGORY_KEYS,
        ENGINEERING_CATEGORY,
        resolve_category_key,
    )
    key = resolve_category_key(normalized)
    if key == ENGINEERING_CATEGORY:
        # «Инженерный разбор» назначается мимо выключателя автоназначения —
        # только через alert.engineer_required, не override'ом обычного алерта.
        logger.warning(
            "inbound alert: uk_category_override=%r is reserved for "
            "alert.engineer_required, falling back (event_id=%s)", normalized, event_id,
        )
        return derived
    if key not in CANONICAL_CATEGORY_KEYS:
        logger.warning(
            "inbound alert: uk_category_override=%r outside category canon, "
            "falling back to derived category (event_id=%s)", normalized, event_id,
        )
        return derived
    return normalized
