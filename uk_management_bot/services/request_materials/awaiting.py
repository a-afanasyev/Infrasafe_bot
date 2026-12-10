"""«Ждёт склад» (И5, design 4.1 шаг 5): «Готово» мастера при инвентаризации.

Склад заблокирован → фото уже в заявке, черновик сохранён, заявка помечается
`awaiting_stock_at` = момент нажатия и остаётся «В работе». Фоновая задача
(цикл доведения API) после снятия блокировки проводит материалы датой нажатия
(И13) и закрывает заявку с `executed_at` = момент нажатия. Отказ по существу
(не хватило остатка, правило фото) — пометка снимается, заявка остаётся «В
работе», менеджеру — внутренний комментарий в истории.

Закрывает только тот исполнитель, кто нажал (`awaiting_stock_by`): переназначенная
заявка пометку теряет. Несколько воркеров API: заявку забирает условный UPDATE
(пометка снимается), при «ждать дальше» — возвращается.
Неожиданный сбой доведения пометку возвращает.
ponytail: падение процесса между захватом и возвратом теряет пометку — мастер
нажимает «Готово» ещё раз; аренда с таймаутом, если это станет заметно.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from sqlalchemy import select, update

from uk_management_bot.database.models.request import Request
from uk_management_bot.services.request_materials import posting as materials_posting
from uk_management_bot.services.request_materials.close import comment_row
from uk_management_bot.utils.business_time import business_date_of
from uk_management_bot.utils.constants import REQUEST_STATUS_IN_PROGRESS
from uk_management_bot.utils.request_workflow import Action, ActionCommand, PrincipalRef, WorkflowError
from uk_management_bot.utils.request_workflow.projections import normalize_status

logger = logging.getLogger(__name__)

#: Отказы, при которых ждать дальше: склад ещё закрыт или сервис недоступен.
KEEP_WAITING = ("warehouse_locked", "accounting_unavailable", "posting_in_progress")


async def mark(session_factory, request_number: str, executor_id: int) -> None:
    """Пометить «ждёт склад» за нажавшего исполнителя; повтор момент нажатия не сдвигает."""
    async with session_factory() as db:
        async with db.begin():
            await db.execute(update(Request).where(Request.request_number == request_number,
                                                   Request.executor_id == executor_id,
                                                   Request.awaiting_stock_at.is_(None))
                             .values(awaiting_stock_at=datetime.now(timezone.utc), awaiting_stock_by=executor_id))


async def _claim(session_factory, request_number: str) -> bool:
    async with session_factory() as db:
        async with db.begin():
            claimed = await db.execute(update(Request).where(Request.request_number == request_number,
                                                             Request.awaiting_stock_at.is_not(None))
                                       .values(awaiting_stock_at=None, awaiting_stock_by=None))
    return claimed.rowcount == 1


async def _release(session_factory, request: Request, pressed, by: int) -> None:
    async with session_factory() as db:
        async with db.begin():
            await db.execute(update(Request).where(Request.request_number == request.request_number,
                                                   Request.awaiting_stock_at.is_(None))
                             .values(awaiting_stock_at=pressed, awaiting_stock_by=by))


async def _give_up(session_factory, request: Request, code: str | None) -> None:
    """Пометка уже снята захватом; с причиной — внутренний комментарий менеджеру в истории."""
    if not code:
        return
    async with session_factory() as db:
        async with db.begin():
            if request.executor_id:
                db.add(comment_row(request.request_number, request.executor_id,
                                   f"Заявка ждала склад, но не закрылась: {code}"))
    logger.warning("awaiting stock %s: не закрылась (%s)", request.request_number, code)


async def _settle_one(session_factory, request: Request, pressed, by: int):
    from uk_management_bot.services.workflow_runner import run_command_async

    actor = await materials_posting.actor_of(session_factory, request.executor_id)
    try:
        posting_id = await materials_posting.post_for_completion(
            session_factory, request.request_number, actor, op_date=business_date_of(pressed))
    except materials_posting.PostingRefused as exc:
        if exc.code in KEEP_WAITING:
            await _release(session_factory, request, pressed, by)
        else:
            await _give_up(session_factory, request, exc.code)
        return None
    command = ActionCommand(command_id=f"stock:{request.request_number}:{pressed.timestamp():.0f}",
                            action=Action.EXECUTOR_COMPLETE,
                            payload={"posting_id": posting_id} if posting_id else {})
    principal = PrincipalRef(kind="user", user_id=request.executor_id, source="api")
    try:  # now = нажатие: executed_at и история — временем «Готово» (И13)
        return await run_command_async(session_factory, request.request_number, principal, command, now=pressed)
    except WorkflowError as exc:
        await _give_up(session_factory, request, getattr(exc, "code", None) or type(exc).__name__)
        return None


async def settle(session_factory) -> int:
    """Провести и закрыть заявки «ждёт склад», если склад открыт. Возвращает число закрытых."""
    from uk_management_bot.services.workflow_notifications import dispatch_notify_intents_detached

    async with session_factory() as db:
        waiting = list((await db.execute(select(Request).where(Request.awaiting_stock_at.is_not(None))
                                         .order_by(Request.awaiting_stock_at).limit(100))).scalars())
    closed = 0
    for stale in waiting:
        pressed, by = stale.awaiting_stock_at, stale.awaiting_stock_by
        if not await _claim(session_factory, stale.request_number):
            continue  # забрал другой воркер
        async with session_factory() as db:  # после захвата — свежая заявка
            request = await db.get(Request, stale.request_number)
        if (normalize_status(request) != REQUEST_STATUS_IN_PROGRESS or not request.executor_id
                or request.executor_id != by):
            continue  # закрыта, отменена или переназначена — пометка снята захватом
        try:
            outcome = await _settle_one(session_factory, request, pressed, by)
        except Exception:  # сбой сети/БД — пометку вернуть, остальные заявки не бросать
            logger.exception("awaiting stock %s: сбой доведения", request.request_number)
            await _release(session_factory, request, pressed, by)
            continue
        if outcome is not None:
            closed += 1
            await dispatch_notify_intents_detached(request.request_number, outcome.post_commit_intents)
    return closed
