"""Обезличивание пользователя (A12-03 по запросу жителя, A13-06 для уже удалённых).

Решение владельца 2026-12-08: профиль обезличивается, заявки ОСТАЮТСЯ (автор
показывается меткой «Удалённый житель»), текст/переписка/фото заявок живут до
плановой очистки по сроку (A12-09). Полное удаление
(`AuthService.delete_user_purging_documents`) НЕ используется: оно стирает заявки и
копирует ФИО/username/Telegram ID в журнал.

Все записи — в транзакции вызывающего (без commit). Порядок важен:
документы (`document_purge`) — ДО `deleted_at`/статуса, иначе триггер 026 удалит
строки раньше и media_id для гигиены не собрать. После commit вызывающий
зовёт `cleanup_after_commit` (медиа документов и состояние диалога в Redis).

`telegram_id` NOT NULL UNIQUE → заменяется на `-users.id`: уникальность
сохраняется, а тот же человек в Telegram регистрируется заново как новый
пользователь. Отрицательный `telegram_id` — признак обезличенного.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import String, cast, delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from uk_management_bot.database.models.audit import AuditLog
from uk_management_bot.database.models.notification import Notification
from uk_management_bot.database.models.refresh_token import RefreshToken
from uk_management_bot.database.models.user import User
from uk_management_bot.database.models.user_apartment import UserApartment
from uk_management_bot.database.models.user_verification import AccessRights, UserVerification
from uk_management_bot.database.models.user_yard import UserYard
from uk_management_bot.services.document_purge import (
    PurgeResult,
    cleanup_purged_documents,
    purge_documents,
)
from uk_management_bot.services.users.status import set_user_status

logger = logging.getLogger(__name__)

RESIDENT_LABEL = "Удалённый житель"
STAFF_LABEL = "Удалённый сотрудник"
AUDIT_ACTION = "user.anonymized"
DELETION_REASON = "Обезличен (ПДн удалены)"

#: Ключи `audit_logs.details`, несущие ПДн. Чистятся только в строках, связанных
#: с обезличиваемым пользователем (актор, его Telegram ID или цель действия).
PII_DETAIL_KEYS = frozenset({
    "telegram_id", "target_telegram_id", "username", "first_name", "last_name",
    "full_name", "old_full_name", "new_full_name", "name", "phone", "email",
    "old_phone", "new_phone",
})
#: Ключи `details`, по которым строка журнала указывает на пользователя-цель.
TARGET_KEYS = ("target_user_id", "user_id", "resident_id")

#: Поля `users`, которые обнуляются целиком.
_PII_USER_FIELDS = (
    "username", "last_name", "phone", "email", "password_hash",
    "password_reset_token", "password_reset_expires_at", "passport_series",
    "passport_number", "birth_date", "verification_notes",
)


class AnonymizationRefused(ValueError):
    """Пользователя нельзя обезличить (уже обезличен / нет такого)."""


@dataclass(frozen=True)
class AnonymizationResult:
    user_id: int
    old_telegram_id: Optional[int]
    purge: PurgeResult
    audit_rows_scrubbed: int


def is_anonymized(user: User) -> bool:
    return user.telegram_id is not None and user.telegram_id < 0


def is_resident_only(user: User) -> bool:
    roles = user.roles or []
    if isinstance(roles, str):  # RolesJSON на sqlite-харнессе может отдать строку
        roles = json.loads(roles or "[]")
    return set(roles) <= {"applicant"}


def _decoded(details: object) -> object:
    """`details`, записанные через `json.dumps`, читаются из JSON-колонки строкой."""
    if not isinstance(details, str):
        return details
    try:
        return json.loads(details)
    except ValueError:
        return details


def _without_pii(value: object) -> object:
    if isinstance(value, dict):
        return {k: _without_pii(v) for k, v in value.items() if k not in PII_DETAIL_KEYS}
    if isinstance(value, list):
        return [_without_pii(v) for v in value]
    return value


def _scrub_details(details: object) -> tuple[object, bool]:
    """(details без ПДн в исходном виде — строка остаётся строкой, изменилось ли)."""
    decoded = _decoded(details)
    cleaned = _without_pii(decoded)
    if cleaned == decoded:
        return details, False
    return (json.dumps(cleaned, ensure_ascii=False) if isinstance(details, str) else cleaned), True


def _targets_user(details: object, user_id: int) -> bool:
    details = _decoded(details)
    if not isinstance(details, dict):
        return False
    return any(str(details.get(k)) == str(user_id) for k in TARGET_KEYS if k in details)


def _target_patterns(user_id: int) -> list[str]:
    """LIKE-шаблоны «ключ цели = user_id» в тексте JSON (json.dumps / jsonb: `"k": v`;
    у строковых `details` кавычка экранирована: `\\"k\\": v`).

    Без привязки к ключу `%28%` для маленьких id захватил бы почти весь журнал.
    Точное совпадение всё равно проверяет `_targets_user`.
    """
    return [f'%{key}{quote}: {user_id}{end}%'
            for key in TARGET_KEYS for quote in ('"', '\\"') for end in (",", "}")]


async def _scrub_audit(db: AsyncSession, user_id: int, telegram_id: Optional[int]) -> int:
    details_text = cast(AuditLog.details, String)
    conds = [AuditLog.user_id == user_id,
             # escape: обратная косая в шаблоне — буквальная (в PostgreSQL она экранирует).
             *(details_text.like(p, escape="!") for p in _target_patterns(user_id))]
    if telegram_id is not None:
        conds.append(AuditLog.telegram_user_id == telegram_id)
    rows = (await db.execute(select(AuditLog).where(or_(*conds)))).scalars().all()
    touched = 0
    for row in rows:
        related = (row.user_id == user_id
                   or (telegram_id is not None and row.telegram_user_id == telegram_id)
                   or _targets_user(row.details, user_id))
        if not related:
            continue  # совпал только текстом (другое число в details) — не трогаем
        cleaned, changed = _scrub_details(row.details)
        if changed or row.telegram_user_id is not None:
            row.details = cleaned
            row.telegram_user_id = None
            touched += 1
    return touched


async def rescrub_audit(db: AsyncSession, user_id: int) -> int:
    """Дочистить журнал уже обезличенного (A15-08): строки без Telegram ID, по внутреннему id."""
    return await _scrub_audit(db, user_id, None)


async def anonymize_user(
    db: AsyncSession, user: User, *, confirmed_by_id: Optional[int], reason: str = DELETION_REASON,
) -> AnonymizationResult:
    """Обезличить пользователя в транзакции вызывающего (commit — снаружи)."""
    if user is None:
        raise AnonymizationRefused("user not found")
    if is_anonymized(user):
        raise AnonymizationRefused("already anonymized")

    user_id, old_tg = user.id, user.telegram_id
    # 1. Документы и ключи — ДО смены статуса (триггер 026).
    purge = await purge_documents(db, user)

    # 2. Связи с квартирами/дворами, сессии, уведомления, пропуска, проверки.
    for model in (UserApartment, UserYard, RefreshToken, Notification, AccessRights, UserVerification):
        await db.execute(delete(model).where(model.user_id == user_id))

    # 3. Журнал: строки остаются, ПДн из них — нет.
    scrubbed = await _scrub_audit(db, user_id, old_tg)

    # 4. Сам профиль. Факт и время согласия на обработку остаются (доказательство).
    for field in _PII_USER_FIELDS:
        setattr(user, field, None)
    user.first_name = RESIDENT_LABEL if is_resident_only(user) else STAFF_LABEL
    user.telegram_id = -user_id
    now = datetime.now(timezone.utc)
    if user.deleted_at is None:
        user.deleted_at = now
    user.deleted_by = confirmed_by_id or user.deleted_by
    user.deletion_reason = reason
    await set_user_status(db, user, "deleted", commit=False)

    # 5. Запись о самом обезличивании — только внутренние id.
    db.add(AuditLog(user_id=confirmed_by_id, action=AUDIT_ACTION,
                    details={"subject_user_id": user_id}))
    await db.flush()
    return AnonymizationResult(user_id=user_id, old_telegram_id=old_tg, purge=purge,
                               audit_rows_scrubbed=scrubbed)


async def cleanup_after_commit(result: AnonymizationResult) -> None:
    """После commit: медиа документов и состояние диалога бота в Redis.

    Сбой только логируется: ПДн в БД уже нет, а блобы документов без ключа
    нечитаемы; FSM-ключи и так истекают по TTL (A12-09).
    """
    await cleanup_purged_documents(result.purge)
    if result.old_telegram_id is None:
        return
    try:
        from redis.asyncio import from_url

        from uk_management_bot.config.settings import settings
        redis = from_url(settings.REDIS_URL)
        tg = str(result.old_telegram_id)
        try:
            # aiogram DefaultKeyBuilder: fsm:<chat_id>:<user_id>:<destiny>:state|data
            async for key in redis.scan_iter(match=f"fsm:*{tg}*", count=200):
                name = key.decode() if isinstance(key, bytes) else key
                if tg in name.split(":"):
                    await redis.delete(key)
        finally:
            await redis.aclose()
    except Exception:  # noqa: BLE001 — гигиена, не приватность
        logger.warning("anonymization: FSM cleanup failed for user_id=%s", result.user_id,
                       exc_info=True)
