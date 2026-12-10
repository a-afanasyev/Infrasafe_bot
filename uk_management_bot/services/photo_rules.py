"""Факты о фото заявки для правила N2 (канон: `guards.missing_photo_groups`).

Канон чистый, поэтому факты собирает раннер ДО транзакции и кладёт в снимок.
Источник — media-service (SSOT фото). Сбой чтения — отказ
(`PhotoFactsUnavailable`), а не пропуск правила.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Mapping, Optional, Union

from uk_management_bot.config.settings import settings
from uk_management_bot.integrations import get_media_client
from uk_management_bot.utils.constants import REQUEST_STATUS_EXECUTED
from uk_management_bot.utils.request_workflow import (
    Action,
    ActionCommand,
    LegacyStatusIntent,
    PhotoFacts,
    PhotoFactsUnavailable,
)

logger = logging.getLogger(__name__)

# Группа правила → категория media-service. Видео — отдельные категории
# (`completion_video`), в подсчёт не входят (Р44).
PHOTO_GROUP_CATEGORIES: Mapping[str, str] = {
    "before": "before_photo",
    "after": "completion_photo",
    "materials": "materials_photo",
}
_COMPLETING_ACTIONS = frozenset({Action.EXECUTOR_COMPLETE, Action.MANAGER_COMPLETE})


def needs_photo_facts(command: Union[ActionCommand, LegacyStatusIntent]) -> bool:
    """Команда ведёт в «Выполнена», и правило фото на площадке включено."""
    if not settings.PHOTO_RULES_ENABLED:
        return False
    if command.payload.get("no_visit_reason") is not None:
        # «Решено без выезда» (И4): фото не нужны, media-service не трогаем.
        # Мастеру поле не пройдёт — его отвергнет схема команды в каноне.
        return False
    if isinstance(command, LegacyStatusIntent):
        return command.target_status == REQUEST_STATUS_EXECUTED
    return command.action in _COMPLETING_ACTIONS


async def _count(client, request_number: str, category: str) -> int:
    # Нужен факт «есть хотя бы одно», а не точное число.
    items = await client.get_request_media(request_number, category=category, limit=1)
    return len(items or [])


async def collect_photo_facts(
        request_number: str,
        pending: Optional[Mapping[str, int]] = None) -> PhotoFacts:
    """Сколько фото каждой группы у заявки. `pending` — фото, приложенные к
    самому запросу и ещё не загруженные (сухой прогон «Готово» идёт раньше
    загрузки фото «после»)."""
    client = get_media_client()
    if client is None:
        raise PhotoFactsUnavailable("photo_facts_unavailable")
    try:
        before, after, materials = await asyncio.gather(*(
            _count(client, request_number, PHOTO_GROUP_CATEGORIES[group])
            for group in ("before", "after", "materials")))
    except Exception as exc:  # noqa: BLE001 — любой сбой чтения = фактов нет
        logger.error("photo rules %s: media-service недоступен: %s",
                     request_number, type(exc).__name__)
        raise PhotoFactsUnavailable("photo_facts_unavailable") from None
    pending = pending or {}
    return PhotoFacts(
        before=before + int(pending.get("before", 0)),
        after=after + int(pending.get("after", 0)),
        materials=materials + int(pending.get("materials", 0)),
        rules_from=settings.PHOTO_RULES_FROM,
    )


async def photo_facts_for(
        command: Union[ActionCommand, LegacyStatusIntent], request_number: str,
        pending: Optional[Mapping[str, int]] = None) -> Optional[PhotoFacts]:
    """Факты для команды либо None, если правило к ней не относится."""
    if not needs_photo_facts(command):
        return None
    return await collect_photo_facts(request_number, pending)
