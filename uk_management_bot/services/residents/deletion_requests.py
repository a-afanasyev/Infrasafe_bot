"""Запросы жителей на удаление своих данных (A12-03, решение владельца 2026-12-08).

Житель просит в личном боте → менеджер подтверждает в «Жителях» → профиль
обезличивается (`services/anonymization`). Канал только для жителей: у аккаунта
с ролями сотрудника его нет. Открытые заявки — отказ с понятным текстом (их
надо закрыть или отменить, иначе исполнитель потеряет связь с автором).
Срок ответа — 3 дня (виден менеджеру по `requested_at`).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from uk_management_bot.database.models.data_deletion_request import (
    STATUS_APPROVED,
    STATUS_PENDING,
    STATUS_REJECTED,
    DataDeletionRequest,
)
from uk_management_bot.database.models.request import Request
from uk_management_bot.database.models.user import User
from uk_management_bot.services import anonymization
from uk_management_bot.utils.request_workflow.projections import normalize_status
from uk_management_bot.utils.request_workflow.types import TERMINAL_STATUSES

ANSWER_WITHIN = timedelta(days=3)

# Коды отказов — ключи локали `data_deletion.refused.<code>` (бот) и detail API.
STAFF = "staff"
OPEN_REQUESTS = "open_requests"
ALREADY_PENDING = "already_pending"
ALREADY_DELETED = "already_deleted"
NOT_PENDING = "not_pending"


class DeletionRefused(ValueError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


async def open_requests_count(db: AsyncSession, user_id: int) -> int:
    rows = (await db.execute(select(Request).where(Request.user_id == user_id))).scalars().all()
    return sum(1 for r in rows if normalize_status(r) not in TERMINAL_STATUSES)


async def _check_eligible(db: AsyncSession, user: User) -> None:
    if user.deleted_at is not None or anonymization.is_anonymized(user):
        raise DeletionRefused(ALREADY_DELETED)
    if not anonymization.is_resident_only(user):
        raise DeletionRefused(STAFF)
    if await open_requests_count(db, user.id):
        raise DeletionRefused(OPEN_REQUESTS)


async def create_request(db: AsyncSession, user: User) -> DataDeletionRequest:
    """Житель просит удалить данные. Commit — здесь (действие из бота)."""
    await _check_eligible(db, user)
    pending = (await db.execute(select(DataDeletionRequest).where(
        DataDeletionRequest.user_id == user.id,
        DataDeletionRequest.status == STATUS_PENDING))).scalar_one_or_none()
    if pending is not None:
        raise DeletionRefused(ALREADY_PENDING)
    entry = DataDeletionRequest(user_id=user.id, status=STATUS_PENDING)
    db.add(entry)
    try:
        await db.commit()
    except IntegrityError:  # гонка двух нажатий — уникальный индекс открытого запроса
        await db.rollback()
        raise DeletionRefused(ALREADY_PENDING) from None
    await db.refresh(entry)
    return entry


async def list_pending(db: AsyncSession) -> list[tuple[DataDeletionRequest, User, int]]:
    rows = (await db.execute(
        select(DataDeletionRequest, User)
        .join(User, User.id == DataDeletionRequest.user_id)
        .where(DataDeletionRequest.status == STATUS_PENDING)
        .order_by(DataDeletionRequest.requested_at)
    )).all()
    return [(entry, user, await open_requests_count(db, user.id)) for entry, user in rows]


def due_at(entry: DataDeletionRequest) -> Optional[datetime]:
    if entry.requested_at is None:
        return None
    at = entry.requested_at
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    return at + ANSWER_WITHIN


async def _lock_pending(db: AsyncSession, request_id: int) -> DataDeletionRequest:
    entry = (await db.execute(select(DataDeletionRequest)
                              .where(DataDeletionRequest.id == request_id)
                              .with_for_update())).scalar_one_or_none()
    if entry is None or entry.status != STATUS_PENDING:
        raise DeletionRefused(NOT_PENDING)
    return entry


def _decide(entry: DataDeletionRequest, status: str, manager_id: int) -> None:
    entry.status = status
    entry.decided_at = datetime.now(timezone.utc)
    entry.decided_by = manager_id


async def approve(db: AsyncSession, request_id: int, *, manager_id: int,
                  ) -> tuple[anonymization.AnonymizationResult, str]:
    """Менеджер подтверждает: обезличить и закоммитить. → (результат, язык жителя).

    Отказ (`DeletionRefused`) откатывает транзакцию. После успеха вызывающий
    зовёт `anonymization.cleanup_after_commit` и уведомляет жителя по
    `result.old_telegram_id`.
    """
    try:
        entry = await _lock_pending(db, request_id)
        user = (await db.execute(select(User).where(User.id == entry.user_id)
                                 .with_for_update())).scalar_one()
        await _check_eligible(db, user)  # с момента запроса могли появиться заявки/роли
        language = user.language or "ru"
        result = await anonymization.anonymize_user(db, user, confirmed_by_id=manager_id)
        _decide(entry, STATUS_APPROVED, manager_id)
        await db.commit()
    except DeletionRefused:
        await db.rollback()
        raise
    return result, language


async def reject(db: AsyncSession, request_id: int, *, manager_id: int, reason: str,
                 ) -> tuple[int, str]:
    """Менеджер отклоняет с причиной и коммитит. → (Telegram ID, язык) для уведомления."""
    try:
        entry = await _lock_pending(db, request_id)
    except DeletionRefused:
        await db.rollback()
        raise
    _decide(entry, STATUS_REJECTED, manager_id)
    entry.reject_reason = reason
    user = (await db.execute(select(User).where(User.id == entry.user_id))).scalar_one()
    telegram_id, language = user.telegram_id, user.language or "ru"
    await db.commit()
    return telegram_id, language
