"""Конвейер мониторинга отключений (services/news_watch/pipeline.py) на aiosqlite.

inbox → дедуп → префильтр по ключевым словам → LLM (мок) → pending/ignored;
auto_publish → объявление на табло (append под FOR UPDATE) + outbox рассылки.
"""
from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from uk_management_bot.config.settings import settings
from uk_management_bot.database.models.notice import Notice
from uk_management_bot.database.models.news_item import (
    BROADCAST_DONE,
    BROADCAST_NONE,
    BROADCAST_PENDING,
    NEWS_STATUS_IGNORED,
    NEWS_STATUS_PENDING,
    NEWS_STATUS_PUBLISHED,
    NEWS_STATUS_REJECTED,
    NewsItem,
)
from uk_management_bot.database.models.user import User
from uk_management_bot.services.news_watch import pipeline
from uk_management_bot.services.news_watch.config import DEFAULT_CONFIG, save_config
from uk_management_bot.services.news_watch.pipeline import Inbound

NOW = datetime(2026, 10, 28, 9, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _llm_budget(monkeypatch):
    """Бюджет LLM не исчерпан. Гарантии лимитера (Redis) — tests/services/test_news_watch_limiter.py."""
    monkeypatch.setattr(pipeline, "news_watch_llm_allowed", AsyncMock(return_value=True))


def _inbound(text="Плановое отключение электроэнергии 29.10 с 10:00 до 16:00 по ул. Тестовая 1-15",
             msg_id=1, chat_id=-1001, title="Электросети"):
    return Inbound(source_chat_id=chat_id, source_message_id=msg_id, chat_title=title,
                   text=text, posted_at=NOW)


def _verdict(**over):
    base = {"relevant": True, "kind": "power", "starts_at": "2026-10-29T10:00:00+05:00",
            "ends_at": "2026-10-29T16:00:00+05:00", "summary_ru": "29.10 10:00–16:00 нет света",
            "summary_uz": "29.10 10:00–16:00 chiroq yo'q", "confidence": 0.92}
    base.update(over)
    return base


@pytest.fixture
async def ctx(el_async_factory, monkeypatch):
    monkeypatch.setattr(settings, "NEWS_WATCH_ENABLED", True)
    async with el_async_factory() as db:
        db.add_all([
            User(id=3, telegram_id=30, first_name="Менеджер", roles='["manager"]', active_role="manager",
                 status="approved", language="ru"),
        ])
        await db.commit()
        await save_config(db, {**DEFAULT_CONFIG, "complex_context": "ЖК Тест, ул. Тестовая 1-20"})
    # Уведомление менеджерам — у роутера (api/news_watch/notify), конвейер Telegram не трогает.
    return el_async_factory, AsyncMock(return_value=True)


def _llm(monkeypatch, verdict):
    calls = []

    async def fake(**kwargs):
        calls.append(kwargs)
        return verdict

    monkeypatch.setattr(pipeline, "llm_json_async", fake)
    return calls


async def _item(factory, item_id=1) -> NewsItem:
    async with factory() as db:
        return (await db.execute(select(NewsItem).where(NewsItem.id == item_id))).scalar_one()


# ───────────── префильтр и LLM ─────────────


def test_prefilter_is_case_insensitive_substring():
    assert pipeline.prefilter("ПЛАНОВОЕ ОТКЛЮЧЕНИЕ воды", ["отключ"]) is True
    assert pipeline.prefilter("Suv ta'minoti to'xtatiladi", ["suv"]) is True
    assert pipeline.prefilter("Поздравляем с праздником", ["отключ", "suv"]) is False
    assert pipeline.prefilter("", ["x"]) is False


def test_prefilter_requires_event_and_resource():
    """Подстрока «вод» есть в «водителей», «газ» — в «газопроводов»: без слова-события
    такие новости уходили в платный LLM (≈40% отсеянных на profk)."""
    res, events = ["вод", "газ", "suv", "gaz"], ["отключ", "авари", "to'xtat"]
    assert pipeline.prefilter("Завтра отключение воды на ул. Тестовая", res, events) is True
    assert pipeline.prefilter("Новые правила для водителей такси", res, events) is False
    assert pipeline.prefilter("Строительство газопроводов идёт по плану", res, events) is False
    assert pipeline.prefilter("Отключение интернета на Чиланзаре", res, events) is False  # нет ресурса


@pytest.mark.parametrize("apostrophe", ["'", "’", "ʻ", "ʼ", "‘", "`"])
def test_prefilter_normalizes_uzbek_apostrophes(apostrophe):
    """Опубликованная 10.11 новость о газе пришла как «to’xtatish» (U+2019)."""
    text = f"tabiiy gazni vaqtincha to{apostrophe}xtatishimizga ruxsat"
    assert pipeline.prefilter(text, ["gaz"], ["to'xtat"]) is True
    assert pipeline.prefilter("gazni vaqtincha to'xtat", ["gaz"], [f"to{apostrophe}xtat"]) is True


def test_prefilter_without_events_keeps_old_behaviour():
    assert pipeline.prefilter("Новые правила для водителей", ["вод"], []) is True


@pytest.mark.asyncio
async def test_resource_without_event_is_ignored_without_llm(ctx, monkeypatch):
    factory, _ = ctx
    calls = _llm(monkeypatch, _verdict())
    async with factory() as db:
        item, _ = await pipeline.ingest(db, _inbound(text="Руководители провели совещание о газопроводах"))
    assert item.status == NEWS_STATUS_IGNORED and calls == []


def test_prompt_asks_for_empty_summaries_when_irrelevant():
    """Пересказ нерелевантной новости на двух языках — выходные токены впустую."""
    assert "relevant=false" in pipeline._BASE_PROMPT and "пустые" in pipeline._BASE_PROMPT


@pytest.mark.asyncio
async def test_prefilter_miss_is_ignored_without_llm(ctx, monkeypatch):
    factory, notify = ctx
    calls = _llm(monkeypatch, _verdict())
    async with factory() as db:
        item, created = await pipeline.ingest(db, _inbound(text="Поздравляем всех с праздником!"))
    assert created is True and item.status == NEWS_STATUS_IGNORED and item.relevant is None
    assert calls == []


@pytest.mark.asyncio
async def test_relevant_news_becomes_pending(ctx, monkeypatch):
    factory, notify = ctx
    calls = _llm(monkeypatch, _verdict())
    async with factory() as db:
        item, created = await pipeline.ingest(db, _inbound())
    assert created and item.status == NEWS_STATUS_PENDING and item.kind == "power"
    assert item.relevant is True and item.confidence == 0.92
    assert item.summary_ru.startswith("29.10") and item.starts_at is not None
    assert "ЖК Тест" in calls[0]["system"] and "Тестовая 1-15" in calls[0]["user"]
    assert calls[0]["model"] == settings.NEWS_WATCH_MODEL


@pytest.mark.asyncio
async def test_irrelevant_news_is_ignored(ctx, monkeypatch):
    factory, notify = ctx
    _llm(monkeypatch, _verdict(relevant=False, confidence=0.95))
    async with factory() as db:
        item, _ = await pipeline.ingest(db, _inbound())
    assert item.status == NEWS_STATUS_IGNORED and item.relevant is False


@pytest.mark.asyncio
async def test_llm_failure_keeps_pending_for_manager(ctx, monkeypatch):
    """LLM недоступен — новость с ключевыми словами не теряется: pending без вердикта."""
    factory, notify = ctx
    _llm(monkeypatch, None)
    async with factory() as db:
        item, _ = await pipeline.ingest(db, _inbound())
    assert item.status == NEWS_STATUS_PENDING and item.relevant is None and item.kind is None


@pytest.mark.asyncio
async def test_bad_verdict_is_treated_as_failure(ctx, monkeypatch):
    factory, _ = ctx
    _llm(monkeypatch, _verdict(kind="COSMIC", confidence=2))
    async with factory() as db:
        item, _ = await pipeline.ingest(db, _inbound())
    assert item.status == NEWS_STATUS_PENDING and item.relevant is None


@pytest.mark.asyncio
async def test_dedup_by_source(ctx, monkeypatch):
    factory, notify = ctx
    calls = _llm(monkeypatch, _verdict())
    async with factory() as db:
        first, created1 = await pipeline.ingest(db, _inbound())
        second, created2 = await pipeline.ingest(db, _inbound(text="другой текст"))
    assert created1 and not created2 and first.id == second.id
    assert len(calls) == 1


# ───────────── публикация ─────────────


@pytest.mark.asyncio
async def test_auto_publish_appends_announcement_and_queues_broadcast(ctx, monkeypatch):
    factory, notify = ctx
    _llm(monkeypatch, _verdict())
    async with factory() as db:
        await save_config(db, {**DEFAULT_CONFIG, "auto_publish": True, "min_confidence": 0.8})
        item, _ = await pipeline.ingest(db, _inbound())
    assert item.status == NEWS_STATUS_PUBLISHED and item.published_at is not None
    assert item.broadcast_status == BROADCAST_PENDING
    async with factory() as db:
        notice = (await db.execute(select(Notice))).scalar_one()
        assert notice.news_item_id == item.id and notice.important is True
        assert (notice.kind, notice.source, notice.status) == ("outage", "news_watch", "published")
        assert "нет света" in notice.text_ru and "chiroq" in notice.text_uz
        assert "электричества" in notice.title_ru.lower()
        # без названного окна новость канала не висит на витрине бессрочно
        assert notice.expires_at is not None


@pytest.mark.asyncio
async def test_board_announcement_has_no_html_tags(ctx, monkeypatch):
    factory, notify = ctx
    _llm(monkeypatch, _verdict(summary_ru='Нет <b>света</b> 5<10 <a href="https://x.example">тут</a>',
                               summary_uz="chiroq <i>yo'q</i>"))
    async with factory() as db:
        await save_config(db, {**DEFAULT_CONFIG, "auto_publish": True, "min_confidence": 0.8})
        item, _ = await pipeline.ingest(db, _inbound())
    async with factory() as db:
        notice = (await db.execute(select(Notice).where(Notice.news_item_id == item.id))).scalar_one()
    assert (notice.text_ru, notice.text_uz) == ("Нет света 5<10 тут", "chiroq yo'q")


@pytest.mark.asyncio
async def test_auto_publish_below_threshold_stays_pending(ctx, monkeypatch):
    factory, _ = ctx
    _llm(monkeypatch, _verdict(confidence=0.5))
    async with factory() as db:
        await save_config(db, {**DEFAULT_CONFIG, "auto_publish": True, "min_confidence": 0.8})
        item, _ = await pipeline.ingest(db, _inbound())
    assert item.status == NEWS_STATUS_PENDING


@pytest.mark.asyncio
async def test_manual_publish_reject_and_guards(ctx, monkeypatch):
    factory, _ = ctx
    _llm(monkeypatch, _verdict())
    async with factory() as db:
        item, _ = await pipeline.ingest(db, _inbound())
        other, _ = await pipeline.ingest(db, _inbound(msg_id=2))
        published = await pipeline.publish(db, item.id, user_id=3)
        assert published.status == NEWS_STATUS_PUBLISHED and published.decided_by == 3
        assert published.broadcast_status == BROADCAST_PENDING
        with pytest.raises(pipeline.NewsWatchError):
            await pipeline.publish(db, item.id, user_id=3)  # повторно — нельзя
        rejected = await pipeline.reject(db, other.id, user_id=3)
        assert rejected.status == NEWS_STATUS_REJECTED and rejected.broadcast_status == BROADCAST_NONE
        with pytest.raises(pipeline.NewsWatchError):
            await pipeline.publish(db, other.id, user_id=3)
        with pytest.raises(pipeline.NewsWatchError):
            await pipeline.publish(db, 999, user_id=3)
    async with factory() as db:
        notices = (await db.execute(select(Notice))).scalars().all()
        assert [n.news_item_id for n in notices] == [item.id]


@pytest.mark.asyncio
async def test_publish_without_broadcast_channels_marks_done(ctx, monkeypatch):
    factory, _ = ctx
    _llm(monkeypatch, _verdict())
    async with factory() as db:
        await save_config(db, {**DEFAULT_CONFIG, "broadcast": {"dm": False, "residents_groups": False}})
        item, _ = await pipeline.ingest(db, _inbound())
        published = await pipeline.publish(db, item.id, user_id=3)
    assert published.broadcast_status == BROADCAST_DONE


@pytest.mark.asyncio
async def test_retry_broadcast_only_from_failed(ctx, monkeypatch):
    factory, _ = ctx
    _llm(monkeypatch, _verdict())
    async with factory() as db:
        item, _ = await pipeline.ingest(db, _inbound())
        await pipeline.publish(db, item.id, user_id=3)
        with pytest.raises(pipeline.NewsWatchError):
            await pipeline.retry_broadcast(db, item.id)
        row = await db.get(NewsItem, item.id)
        row.broadcast_status = "failed"
        row.broadcast_attempts = 5
        await db.commit()
        retried = await pipeline.retry_broadcast(db, item.id)
        assert retried.broadcast_status == BROADCAST_PENDING and retried.broadcast_attempts == 0
        assert retried.broadcast_cursor == 0 or retried.broadcast_cursor >= 0


@pytest.mark.asyncio
async def test_flag_off_rejects_ingest(ctx, monkeypatch):
    factory, _ = ctx
    monkeypatch.setattr(settings, "NEWS_WATCH_ENABLED", False)
    async with factory() as db:
        with pytest.raises(pipeline.NewsWatchError):
            await pipeline.ingest(db, _inbound())


@pytest.mark.asyncio
async def test_news_instructions_from_auto_manager_config_in_prompt(ctx, monkeypatch):
    """Правила УК для новостей живут в auto_manager_config.ai.news_instructions."""
    from uk_management_bot.services.auto_manager.config import DEFAULT_CONFIG as AM
    from uk_management_bot.services.auto_manager.config import save_config as save_am

    factory, _ = ctx
    calls = _llm(monkeypatch, _verdict())
    async with factory() as db:
        await save_am(db, {**AM, "ai": {**AM["ai"], "news_instructions": "Наш дом — 7-й корпус."}})
        await pipeline.ingest(db, _inbound())
    assert "Правила управляющей компании" in calls[0]["system"] and "7-й корпус" in calls[0]["system"]
    assert "ЖК Тест" in calls[0]["system"]   # описание комплекса остаётся отдельно


@pytest.mark.parametrize("raw, expected", [
    ('Нет <b>воды</b> <a href="https://x.example">тут</a>', "Нет воды тут"),
    ("давление 5<10 и a < b > c", "давление 5<10 и a < b > c"),  # сравнения — не теги
    ("<!-- c --><br/>строка</p>", "строка"),
    ("без тегов & amp", "без тегов & amp"),
])
def test_strip_tags(raw, expected):
    from uk_management_bot.services.news_watch.pipeline import strip_tags

    assert strip_tags(raw) == expected


# ───────────── A15-07: время и дата ─────────────


async def test_naive_time_is_local_and_model_gets_publication_date(ctx, monkeypatch):
    factory, _ = ctx
    calls = _llm(monkeypatch, _verdict(starts_at="2026-10-29T10:00:00", ends_at="2026-10-29T14:00:00"))
    async with factory() as db:
        item, _created = await pipeline.ingest(db, _inbound())
    parsed = pipeline._parse_iso("2026-10-29T10:00:00")
    assert parsed.astimezone(timezone.utc) == datetime(2026, 10, 29, 5, tzinfo=timezone.utc)
    assert item.starts_at is not None and item.ends_at is not None
    assert "Дата публикации (Ташкент): 2026-10-28 14:00" in calls[0]["user"]
    assert "2026-10-28" not in calls[0]["system"], "дата в system сломала бы кэш промпта"


@pytest.mark.parametrize("starts, ends, kept", [
    ("2026-10-29T10:00:00", "2026-10-29T14:00:00", True),
    ("2025-10-29T10:00:00", "2025-10-29T14:00:00", False),   # год угадан неверно
    ("2026-10-29T14:00:00", "2026-10-29T10:00:00", False),   # окно перевёрнуто
    ("2026-10-20T10:00:00", None, True),                     # уже идёт, конца не назвали
    ("2025-10-29T10:00:00", None, False),
    (None, None, True),
])
def test_wrong_window_is_dropped(starts, ends, kept):
    parsed = pipeline._parse_iso(starts), pipeline._parse_iso(ends)
    assert pipeline._sane_window(*parsed, NOW) == (parsed if kept else (None, None))


async def test_parallel_duplicate_returns_first_row(ctx, monkeypatch):
    """A15-30: повтор юзербота во время вызова модели — не 500."""
    factory, _ = ctx

    async def slow(**_kwargs):
        async with factory() as other:
            other.add(NewsItem(source_chat_id=-1001, source_message_id=1, raw_text="t",
                               status=NEWS_STATUS_PENDING, broadcast_status=BROADCAST_NONE))
            await other.commit()
        return _verdict()

    monkeypatch.setattr(pipeline, "llm_json_async", slow)
    async with factory() as db:
        item, created = await pipeline.ingest(db, _inbound())
    assert created is False and item.source_message_id == 1
