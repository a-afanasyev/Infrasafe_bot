"""Конвейер мониторинга отключений: inbox → решение → объявление + рассылка.

``ingest``: дедуп по (source_chat_id, source_message_id) → детерминированный
префильтр по ``keywords`` (нет совпадения → ``ignored``, LLM не зовём) → LLM
(``services/llm``, structured output: релевантна ли новость комплексу по
``complex_context``) → ``pending`` (менеджеру — уведомление) или ``ignored``.
Отказ LLM — ``pending`` без вердикта: новость с ключевыми словами не должна
потеряться молча. ``auto_publish`` при уверенности ≥ порога публикует сразу.

``publish``: объявление на табло (``board_config.announcements``, под FOR
UPDATE в той же транзакции) + outbox рассылки (``broadcast_status=pending``,
воркер — ``services/news_watch/broadcast``). Повторная публикация запрещена;
``retry_broadcast`` — только из ``failed``.
"""
from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import Optional, Sequence

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from uk_management_bot.config.settings import settings
from uk_management_bot.database.models.news_item import (
    BROADCAST_DONE,
    BROADCAST_FAILED,
    BROADCAST_NONE,
    BROADCAST_PENDING,
    NEWS_KINDS,
    NEWS_STATUS_IGNORED,
    NEWS_STATUS_PENDING,
    NEWS_STATUS_PUBLISHED,
    NEWS_STATUS_REJECTED,
    NewsItem,
)
from uk_management_bot.database.models.notice import (
    NOTICE_KIND_OUTAGE,
    NOTICE_SOURCE_NEWS_WATCH,
    NOTICE_STATUS_PUBLISHED,
    Notice,
)
from uk_management_bot.services.llm.client import llm_json_async
from uk_management_bot.services.news_watch.config import load_config, normalize_word
from uk_management_bot.services.news_watch.limiter import news_watch_llm_allowed
from uk_management_bot.utils.business_time import BUSINESS_TZ, to_business

logger = logging.getLogger(__name__)

_TEXT_LIMIT = 3000
_SUMMARY_LIMIT = 500
# Сколько суток показывать новость канала, если окно отключения не названо.
_SHOW_DAYS = 3
# Начало без конца, названное раньше публикации на столько, — ошибка модели в годе или месяце.
_STALE_START = timedelta(days=30)
_MAX_TOKENS = 500
_ICONS = {"power": "⚡", "water": "💧", "gas": "🔥", "heating": "🌡", "internet": "🌐", "other": "📢"}


class NewsWatchError(Exception):
    """Нарушение контракта конвейера (неверный статус, нет новости, флаг выключен)."""


@dataclass(frozen=True)
class Inbound:
    source_chat_id: int
    source_message_id: int
    chat_title: Optional[str]
    text: str
    posted_at: Optional[datetime]


# ───────────── правила ─────────────


def prefilter(text: str, keywords: list[str], event_keywords: Sequence[str] = ()) -> bool:
    """Есть ли в тексте слово-ресурс И (если список задан) слово-событие.

    Подстрока без регистра, апострофы узбекского сведены к одному.
    """
    if not text:
        return False
    lowered = normalize_word(text)

    def hit(words) -> bool:
        return any(word and normalize_word(word) in lowered for word in words)

    return hit(keywords) and (not event_keywords or hit(event_keywords))


# ───────────── LLM ─────────────


def _schema() -> dict:
    # Плоская схема (structured outputs): словари и диапазоны — в _parse_verdict.
    return {
        "type": "object",
        "properties": {
            "relevant": {"type": "boolean"},
            "kind": {"type": "string"},
            "starts_at": {"type": ["string", "null"]},
            "ends_at": {"type": ["string", "null"]},
            "summary_ru": {"type": "string"},
            "summary_uz": {"type": "string"},
            "confidence": {"type": "number"},
        },
        "required": ["relevant", "kind", "starts_at", "ends_at", "summary_ru", "summary_uz", "confidence"],
        "additionalProperties": False,
    }


_BASE_PROMPT = (
    "Ты — диспетчер управляющей компании жилого комплекса. Тебе дают сообщение из "
    "Telegram-канала коммунальной службы или хокимията (русский или узбекский язык, "
    "узбекский бывает кириллицей и латиницей) и описание нашего комплекса. "
    "Определи, касается ли сообщение НАШЕГО комплекса: отключение или ограничение "
    "электричества, воды, газа, отопления, интернета, плановые работы, аварии — "
    "именно по нашим адресам/району/махалле/ориентирам из описания. Общегородские "
    "новости без привязки к нашему району, реклама, поздравления — не касаются.\n"
    "Верни JSON: relevant (true/false); kind — power|water|gas|heating|internet|other; "
    "starts_at/ends_at — ISO 8601 с датой и временем, если они названы, иначе null; "
    "время в сообщениях местное (Ташкент, UTC+5): пиши его как в сообщении, со смещением +05:00; "
    "недостающие год, месяц и день («завтра», «29-го») считай от даты публикации — она дана "
    "вместе с сообщением; summary_ru и summary_uz — одно-два предложения "
    "для жителей на каждом языке: что отключают, где, когда (без ссылок и телефонов); "
    "confidence — уверенность 0..1, что это про наш комплекс. Если relevant=false — "
    "summary_ru и summary_uz пустые строки (пересказ не нужен)."
)


_INSTRUCTIONS_HEADER = "Правила управляющей компании (обязательны к учёту):"


@lru_cache(maxsize=8)
def _system_prompt(complex_context: str, instructions: str = "") -> str:
    """Стабильный префикс (кэшируется провайдером) + описание комплекса +
    правила УК со страницы «Правила ИИ» (``auto_manager_config.ai.news_instructions``)."""
    base = f"{_BASE_PROMPT}\n\nОписание нашего комплекса:\n{complex_context or '—'}"
    return f"{base}\n\n{_INSTRUCTIONS_HEADER}\n{instructions}" if instructions else base


def _parse_iso(raw: object) -> Optional[datetime]:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        value = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    # Без зоны модель пишет время из новости, то есть местное.
    return value if value.tzinfo is not None else value.replace(tzinfo=BUSINESS_TZ)


def _sane_window(starts: Optional[datetime], ends: Optional[datetime],
                 posted: datetime) -> tuple[Optional[datetime], Optional[datetime]]:
    """Окно отключения или (None, None), если модель ошиблась с датой: конец не позже
    начала либо раньше самой публикации. Без окна новость живёт ``_SHOW_DAYS`` суток."""
    if ends is not None and (ends <= posted or (starts is not None and ends <= starts)):
        return None, None
    if ends is None and starts is not None and starts < posted - _STALE_START:
        return None, None
    return starts, ends


def _parse_verdict(payload: dict) -> Optional[dict]:
    """Python-валидация ответа модели; битый ответ → None (как отказ LLM)."""
    try:
        relevant = bool(payload["relevant"])
        kind = str(payload["kind"] or "").lower()
        confidence = float(payload["confidence"])
        summary_ru = str(payload.get("summary_ru") or "").strip()[:_SUMMARY_LIMIT]
        summary_uz = str(payload.get("summary_uz") or "").strip()[:_SUMMARY_LIMIT]
    except (KeyError, TypeError, ValueError):
        return None
    if isinstance(payload.get("confidence"), (bool, str)) or not (math.isfinite(confidence) and 0.0 <= confidence <= 1.0):
        return None
    if kind not in NEWS_KINDS:
        return None
    return {
        "relevant": relevant, "kind": kind, "confidence": confidence,
        "summary_ru": summary_ru, "summary_uz": summary_uz,
        "starts_at": _parse_iso(payload.get("starts_at")), "ends_at": _parse_iso(payload.get("ends_at")),
    }


async def classify_async(text: str, complex_context: str, instructions: str = "",
                         posted_at: Optional[datetime] = None) -> Optional[dict]:
    posted = posted_at or datetime.now(timezone.utc)
    if posted.tzinfo is None:
        posted = posted.replace(tzinfo=timezone.utc)
    payload = await llm_json_async(
        system=_system_prompt(complex_context, instructions),
        # Дата — в сообщении, а не в system: тот кэшируется провайдером.
        user=(f"Дата публикации (Ташкент): {to_business(posted):%Y-%m-%d %H:%M}\n"
              f"Сообщение:\n{text[:_TEXT_LIMIT]}"),  # html-raw: промпт LLM, не Telegram
        schema=_schema(),
        model=settings.NEWS_WATCH_MODEL,
        timeout=settings.NEWS_WATCH_LLM_TIMEOUT,
        max_tokens=_MAX_TOKENS,
        effort=settings.AI_MANAGER_EFFORT,
        retry_allowed=news_watch_llm_allowed,  # повтор — тоже платный вызов, из того же бюджета
        tag="news_watch",
    )
    verdict = _parse_verdict(payload) if payload is not None else None
    if verdict is None:
        return None
    starts, ends = _sane_window(verdict["starts_at"], verdict["ends_at"], posted)
    return {**verdict, "starts_at": starts, "ends_at": ends}


# ───────────── inbox ─────────────


async def _news_instructions(db: AsyncSession) -> str:
    """Правила УК для новостей — из конфига автоменеджера (страница «Правила ИИ»)."""
    from uk_management_bot.services.auto_manager.config import load_config as load_auto_manager_config

    return (await load_auto_manager_config(db))["ai"].get("news_instructions", "")


async def _find_by_source(db: AsyncSession, inbound: Inbound) -> Optional[NewsItem]:
    return (await db.execute(
        select(NewsItem).where(NewsItem.source_chat_id == inbound.source_chat_id,
                               NewsItem.source_message_id == inbound.source_message_id)
    )).scalar_one_or_none()


async def ingest(db: AsyncSession, inbound: Inbound) -> tuple[NewsItem, bool]:
    """Принять новость. Возвращает (строка, создана ли сейчас). Коммитит."""
    if not settings.NEWS_WATCH_ENABLED:
        raise NewsWatchError("news-watch выключен")
    existing = await _find_by_source(db, inbound)
    if existing is not None:
        return existing, False

    cfg = await load_config(db)
    item = NewsItem(
        source_chat_id=inbound.source_chat_id, source_message_id=inbound.source_message_id,
        chat_title=(inbound.chat_title or "")[:255] or None, raw_text=inbound.text,
        posted_at=inbound.posted_at, status=NEWS_STATUS_IGNORED, broadcast_status=BROADCAST_NONE,
    )
    if prefilter(inbound.text, cfg["keywords"], cfg["event_keywords"]):
        if await news_watch_llm_allowed():
            verdict = await classify_async(inbound.text, cfg["complex_context"], await _news_instructions(db),
                                           inbound.posted_at)
        else:
            # A11-CODE-02: бюджет исчерпан или Redis недоступен — LLM не зовём,
            # новость не теряется: pending без вердикта, решает человек.
            logger.warning("news_watch: llm budget exhausted, item from %s left for manager",
                           inbound.source_chat_id)
            verdict = None
        if verdict is None:
            item.status = NEWS_STATUS_PENDING  # LLM недоступен — решает человек
        else:
            item.relevant = verdict["relevant"]
            item.kind, item.confidence = verdict["kind"], verdict["confidence"]
            item.summary_ru, item.summary_uz = verdict["summary_ru"], verdict["summary_uz"]
            item.starts_at, item.ends_at = verdict["starts_at"], verdict["ends_at"]
            item.status = NEWS_STATUS_PENDING if verdict["relevant"] else NEWS_STATUS_IGNORED
    db.add(item)
    try:
        await db.flush()
    except IntegrityError:
        # Юзербот повторил запрос, пока шёл вызов модели: первый успел записать.
        await db.rollback()
        existing = await _find_by_source(db, inbound)
        if existing is None:
            raise
        return existing, False

    if (item.status == NEWS_STATUS_PENDING and item.relevant and cfg["auto_publish"]
            and (item.confidence or 0.0) >= cfg["min_confidence"]):
        await _publish_item(db, item, user_id=None, cfg=cfg)
    await db.commit()
    await db.refresh(item)

    logger.info("news_watch: item %s from %s → %s (kind=%s conf=%s)",
                item.id, inbound.source_chat_id, item.status, item.kind, item.confidence)
    return item, True


# ───────────── публикация ─────────────


# Тег = «<» + буква, «/» или «!»: «5<10» и «a < b» тегами не считаются.
_TAG_RE = re.compile(r"<[/!A-Za-z][^<>]*>")


def strip_tags(text: str) -> str:
    """Текст новости для Telegram без HTML-тегов (экранирование — в точке вывода)."""
    return _TAG_RE.sub("", text)


def kind_title(kind: Optional[str], lang: str) -> str:
    from uk_management_bot.utils.helpers import get_text

    return get_text(f"news_watch.kind.{kind if kind in NEWS_KINDS else 'other'}", language=lang)


def notice_from(item: NewsItem, *, user_id: Optional[int]) -> Notice:
    """Запись ленты «Новости и уведомления» из одобренной новости канала.

    Показывается, пока идёт отключение; без названного окна — ``_SHOW_DAYS``
    суток с публикации (раньше такие объявления висели на табло бессрочно).
    """
    published = item.published_at or datetime.now(timezone.utc)
    return Notice(
        kind=NOTICE_KIND_OUTAGE,
        resource=item.kind if item.kind in NEWS_KINDS else "other",
        source=NOTICE_SOURCE_NEWS_WATCH,
        news_item_id=item.id,
        title_ru=kind_title(item.kind, "ru"),
        title_uz=kind_title(item.kind, "uz"),
        text_ru=strip_tags(item.summary_ru or item.raw_text[:_SUMMARY_LIMIT]),
        text_uz=strip_tags(item.summary_uz or item.raw_text[:_SUMMARY_LIMIT]),
        icon=_ICONS.get(item.kind or "other", "📢"),
        important=True,
        status=NOTICE_STATUS_PUBLISHED,
        publish_at=published,
        starts_at=item.starts_at,
        ends_at=item.ends_at,
        expires_at=item.ends_at or published + timedelta(days=_SHOW_DAYS),
        created_by=user_id,
    )


async def _publish_item(db: AsyncSession, item: NewsItem, *, user_id: Optional[int], cfg: dict) -> None:
    item.status = NEWS_STATUS_PUBLISHED
    item.published_at = datetime.now(timezone.utc)
    item.decided_by = user_id
    wants_broadcast = cfg["broadcast"]["dm"] or cfg["broadcast"]["residents_groups"]
    item.broadcast_status = BROADCAST_PENDING if wants_broadcast else BROADCAST_DONE
    item.broadcast_attempts, item.broadcast_cursor = 0, 0
    # Повторная публикация той же новости не дублирует запись (uq news_item_id).
    existing = await db.execute(select(Notice.id).where(Notice.news_item_id == item.id))
    if existing.scalar_one_or_none() is None:
        db.add(notice_from(item, user_id=user_id))
        await db.flush()


async def _get_item(db: AsyncSession, item_id: int) -> NewsItem:
    # Блокировка: «Опубликовать» и «Отклонить» одновременно — решает первый.
    item = await db.get(NewsItem, item_id, with_for_update=True, populate_existing=True)
    if item is None:
        raise NewsWatchError(f"новость {item_id} не найдена")
    return item


async def publish(db: AsyncSession, item_id: int, *, user_id: int) -> NewsItem:
    item = await _get_item(db, item_id)
    if item.status != NEWS_STATUS_PENDING:
        raise NewsWatchError(f"новость {item_id}: публиковать можно только из pending, сейчас {item.status}")
    await _publish_item(db, item, user_id=user_id, cfg=await load_config(db))
    await db.commit()
    await db.refresh(item)
    return item


async def reject(db: AsyncSession, item_id: int, *, user_id: int) -> NewsItem:
    item = await _get_item(db, item_id)
    if item.status != NEWS_STATUS_PENDING:
        raise NewsWatchError(f"новость {item_id}: отклонить можно только из pending, сейчас {item.status}")
    item.status, item.decided_by = NEWS_STATUS_REJECTED, user_id
    await db.commit()
    await db.refresh(item)
    return item


async def retry_broadcast(db: AsyncSession, item_id: int) -> NewsItem:
    """failed → pending; курсор НЕ сбрасывается (уже получившие не получат дубль)."""
    item = await _get_item(db, item_id)
    if item.status != NEWS_STATUS_PUBLISHED or item.broadcast_status != BROADCAST_FAILED:
        raise NewsWatchError(f"новость {item_id}: повтор рассылки только из failed")
    item.broadcast_status, item.broadcast_attempts, item.broadcast_next_at = BROADCAST_PENDING, 0, None
    await db.commit()
    await db.refresh(item)
    return item
