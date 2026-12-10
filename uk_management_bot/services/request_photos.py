"""Удаление и замена фото работ («Материалы v2», этап 0, N7).

Фото работ — группы «до» (`before_photo`) и «после» (`completion_photo`).
Удаление = архивация в media-service с причиной и запись в журнал; замена —
загрузка нового фото той же группы и архивация старого одной операцией.

Кто может:
* менеджер (`requests.photos.manage`) — любое фото работ, всегда (Р8);
* мастер — только СВОЁ фото и только до выполнения заявки (Р28).

В выполненной заявке при включённом правиле фото последнее фото обязательной
группы нельзя удалить — только заменить (Р47). Опубликованное фото
media-service не отдаёт (publication-lock) — отказ `photo_published`.

ponytail: опубликованное фото не перепубликуется само — сначала снять
публикацию отчёта; автообновление через сагу work-reports — когда понадобится.
"""
from __future__ import annotations

import logging
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from uk_management_bot.authz import can
from uk_management_bot.config.settings import settings
from uk_management_bot.database.models.audit import AuditLog
from uk_management_bot.integrations import get_media_client
from uk_management_bot.services.executor_completion import (
    CompletionRefused,
    upload_executor_photo,
    validate_completion_photo,
)
from uk_management_bot.services.request_access import can_upload_completion_async
from uk_management_bot.utils.constants import (
    REQUEST_STATUS_APPROVED,
    REQUEST_STATUS_CLARIFICATION,
    REQUEST_STATUS_COMPLETED,
    REQUEST_STATUS_EXECUTED,
    REQUEST_STATUS_IN_PROGRESS,
    REQUEST_STATUS_PURCHASE,
)
from uk_management_bot.utils.request_workflow import normalize_status

logger = logging.getLogger(__name__)

WORK_PHOTO_CATEGORIES = frozenset({"before_photo", "completion_photo", "materials_photo"})
_OPEN_STATUSES = frozenset({
    REQUEST_STATUS_IN_PROGRESS, REQUEST_STATUS_PURCHASE, REQUEST_STATUS_CLARIFICATION})
_DONE_STATUSES = frozenset({
    REQUEST_STATUS_EXECUTED, REQUEST_STATUS_COMPLETED, REQUEST_STATUS_APPROVED})
_MEDIA_LIST_LIMIT = 200


class PhotoChangeRefused(Exception):
    """Отказ с машинным кодом (`detail` ответа) и HTTP-статусом."""

    def __init__(self, code: str, http_status: int):
        super().__init__(code)
        self.code = code
        self.http_status = http_status


async def _find_work_photo(request_number: str, media_id: int) -> tuple[dict, int]:
    """Фото работ ЭТОЙ заявки и число фото в его группе. Чужой `media_id`
    (другая заявка, фото жителя, документ) — 404, как несуществующий."""
    client = get_media_client()
    if client is None:
        raise PhotoChangeRefused("media_unavailable", 503)
    try:
        items = await client.get_request_media(request_number, limit=_MEDIA_LIST_LIMIT)
    except Exception as exc:  # noqa: BLE001 — любой сбой чтения = сервис недоступен
        logger.error("photos %s: media-service недоступен: %s", request_number, type(exc).__name__)
        raise PhotoChangeRefused("media_unavailable", 503) from None
    items = items or []
    item = next((i for i in items if i.get("id") == media_id
                 and i.get("category") in WORK_PHOTO_CATEGORIES), None)
    if item is None:
        raise PhotoChangeRefused("photo_not_found", 404)
    group_size = sum(1 for i in items if i.get("category") == item["category"]
                     and i.get("file_type") == "photo")
    return item, group_size


async def _check_allowed(db: AsyncSession, user, request, item: dict) -> None:
    if can(user, "requests.photos.manage"):
        return
    own = item.get("uploaded_by_user_id") == user.id
    if not own or not await can_upload_completion_async(db, user, request):
        raise PhotoChangeRefused("not_allowed", 403)
    if normalize_status(request) not in _OPEN_STATUSES:
        raise PhotoChangeRefused("invalid_status", 409)


async def _archive(media_id: int, reason: str) -> None:
    client = get_media_client()
    try:
        status = await client.archive_media(media_id, reason) if client else 503
    except Exception as exc:  # noqa: BLE001 — сеть/таймаут = сервис недоступен
        logger.error("photos: архивация %s не удалась: %s", media_id, type(exc).__name__)
        raise PhotoChangeRefused("media_unavailable", 503) from None
    if status == 200:
        return
    if status == 404:
        raise PhotoChangeRefused("photo_not_found", 404)
    if status == 409:
        raise PhotoChangeRefused("photo_published", 409)
    raise PhotoChangeRefused("media_unavailable", 503)


def _log(db: AsyncSession, user, action: str, request_number: str, item: dict,
         reason: str, new_media_id: Optional[int] = None) -> None:
    db.add(AuditLog(
        user_id=user.id, telegram_user_id=user.telegram_id, action=action,
        details={"request_number": request_number, "media_id": item["id"],
                 "category": item["category"], "reason": reason,
                 **({"new_media_id": new_media_id} if new_media_id else {})},
    ))


async def remove_work_photo(db: AsyncSession, user, request, media_id: int, reason: str) -> None:
    item, group_size = await _find_work_photo(request.request_number, media_id)
    await _check_allowed(db, user, request, item)
    if (settings.PHOTO_RULES_ENABLED and normalize_status(request) in _DONE_STATUSES
            and item.get("file_type") == "photo" and group_size <= 1):
        raise PhotoChangeRefused("last_required_photo", 409)
    await _archive(media_id, reason)
    _log(db, user, "request.photo_removed", request.request_number, item, reason)
    await db.commit()


async def replace_work_photo(db: AsyncSession, user, request, media_id: int,
                             reason: str, photo_bytes: bytes) -> int:
    """Новое фото той же группы вместо старого; возвращает новый `media_id`."""
    item, _ = await _find_work_photo(request.request_number, media_id)
    await _check_allowed(db, user, request, item)
    try:
        mime = validate_completion_photo(photo_bytes)
        new_id = await upload_executor_photo(
            request.request_number, user.id, photo_bytes, mime,
            category=item["category"], name_suffix="replace")
    except CompletionRefused as exc:
        raise PhotoChangeRefused(exc.code, exc.http_status) from None
    if new_id == media_id:
        # Контроль повторов вернул ту же запись: прислан тот же файл.
        raise PhotoChangeRefused("same_photo", 409)
    await _archive(media_id, reason)
    _log(db, user, "request.photo_replaced", request.request_number, item, reason, new_id)
    await db.commit()
    return new_id
