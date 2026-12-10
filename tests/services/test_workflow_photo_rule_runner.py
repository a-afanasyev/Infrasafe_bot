"""Правило фото N2: сбор фактов (`services/photo_rules`) и sync-раннер.

Async-раннер и сухой прогон «Готово» — `tests/api/test_request_complete_with_photo.py`.
"""
from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import uk_management_bot.services.photo_rules as photo_rules
import uk_management_bot.utils.constants as C
from uk_management_bot.config.settings import _parse_utc_datetime, settings
from uk_management_bot.database.models.request import Request
from uk_management_bot.database.models.user import User
from uk_management_bot.database.session import Base
from uk_management_bot.services.workflow_runner import run_command_sync
from uk_management_bot.utils.request_workflow import (
    Action,
    ActionCommand,
    LegacyStatusIntent,
    PhotoFacts,
    PhotoFactsUnavailable,
    PhotosRequired,
    PrincipalRef,
)

NUMBER = "261209-001"
MANAGER = PrincipalRef(kind="user", user_id=3, source="telegram")
COMPLETE = ActionCommand("c1", Action.MANAGER_COMPLETE, {})


@pytest.fixture()
def factory():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    SF = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    s = SF()
    s.add(User(id=3, telegram_id=3, first_name="Mgr", roles='["manager"]',
               active_role="manager", status="approved", language="ru"))
    s.add(User(id=4, telegram_id=4, first_name="Exec", roles='["executor"]',
               active_role="executor", status="approved", language="ru"))
    s.add(Request(request_number=NUMBER, user_id=3, category="c", description="d",
                  urgency="low", status=C.REQUEST_STATUS_IN_PROGRESS, executor_id=4,
                  assigned_at=datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)))
    s.commit()
    s.close()
    yield SF
    engine.dispose()


@pytest.fixture()
def rule_on(monkeypatch):
    monkeypatch.setattr(settings, "PHOTO_RULES_ENABLED", True)
    monkeypatch.setattr(settings, "PHOTO_RULES_FROM", None)


def _status(SF):
    s = SF()
    try:
        return s.query(Request).filter_by(request_number=NUMBER).one().status
    finally:
        s.close()


def _media(counts: dict[str, int]):
    client = MagicMock()

    async def get_request_media(number, category=None, limit=50, retries=None):
        assert number == NUMBER
        return [{"id": i, "category": category} for i in range(counts.get(category, 0))][:limit]

    client.get_request_media = AsyncMock(side_effect=get_request_media)
    return client


# --- sync-раннер -------------------------------------------------------------

def test_flag_off_completes_without_photos(factory):
    out = run_command_sync(factory, NUMBER, MANAGER, COMPLETE)
    assert out.new_status == C.REQUEST_STATUS_EXECUTED


def test_flag_off_ignores_passed_facts(factory):
    """Выключенное правило не включается тем, что адаптер передал факты."""
    out = run_command_sync(factory, NUMBER, MANAGER, COMPLETE, photos=PhotoFacts())
    assert out.new_status == C.REQUEST_STATUS_EXECUTED


def test_flag_on_without_facts_fails_closed(factory, rule_on):
    with pytest.raises(PhotoFactsUnavailable):
        run_command_sync(factory, NUMBER, MANAGER, COMPLETE)
    assert _status(factory) == C.REQUEST_STATUS_IN_PROGRESS


def test_flag_on_missing_photos_rejected(factory, rule_on):
    with pytest.raises(PhotosRequired) as exc:
        run_command_sync(factory, NUMBER, MANAGER, COMPLETE,
                         photos=PhotoFacts(before=1, after=0))
    assert exc.value.missing == ("after",)
    assert _status(factory) == C.REQUEST_STATUS_IN_PROGRESS


def test_flag_on_with_photos_completes(factory, rule_on):
    out = run_command_sync(factory, NUMBER, MANAGER, COMPLETE,
                           photos=PhotoFacts(before=1, after=1))
    assert out.new_status == C.REQUEST_STATUS_EXECUTED


def test_materials_in_draft_need_materials_photo(factory, rule_on):
    """N2: в черновике израсходованный материал — без его фото «Выполнена» нельзя.
    Наличие материалов раннер берёт из БД заявки, не из фактов адаптера."""
    from uk_management_bot.database.models.request_material import RequestMaterialLine
    s = factory()
    s.add(RequestMaterialLine(line_id="m1", request_number=NUMBER, kind="used", material_id=None,
                              material_name="Хомут", qty=1, state="draft", added_by=1))
    s.commit()
    s.close()
    with pytest.raises(PhotosRequired) as exc:
        run_command_sync(factory, NUMBER, MANAGER, COMPLETE, photos=PhotoFacts(before=1, after=1))
    assert exc.value.missing == ("materials",)
    out = run_command_sync(factory, NUMBER, MANAGER, COMPLETE,
                           photos=PhotoFacts(before=1, after=1, materials=1))
    assert out.new_status == C.REQUEST_STATUS_EXECUTED


def test_legacy_status_intent_is_covered(factory, rule_on):
    """PATCH {status: Выполнена} — тот же переход, то же правило."""
    intent = LegacyStatusIntent("p1", C.REQUEST_STATUS_EXECUTED, {})
    with pytest.raises(PhotosRequired):
        run_command_sync(factory, NUMBER, MANAGER, intent, photos=PhotoFacts())


def test_other_commands_do_not_need_facts(factory, rule_on):
    out = run_command_sync(factory, NUMBER, MANAGER,
                           ActionCommand("x", Action.CANCEL, {"reason": "дубль"}))
    assert out.new_status == C.REQUEST_STATUS_CANCELLED


# --- сбор фактов -------------------------------------------------------------

@pytest.mark.asyncio
async def test_collect_counts_groups_and_pending(monkeypatch, rule_on):
    rules_from = datetime(2026, 12, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(settings, "PHOTO_RULES_FROM", rules_from)
    # Видео «после» — другая категория, в подсчёт не входит (Р44).
    client = _media({"before_photo": 1, "completion_video": 2})
    monkeypatch.setattr(photo_rules, "get_media_client", lambda: client)

    facts = await photo_rules.collect_photo_facts(NUMBER)
    assert facts == PhotoFacts(before=1, after=0, rules_from=rules_from)
    asked = {c.kwargs["category"] for c in client.get_request_media.await_args_list}
    assert asked == {"before_photo", "completion_photo", "materials_photo"}

    facts = await photo_rules.collect_photo_facts(NUMBER, {"after": 1})
    assert (facts.before, facts.after) == (1, 1)


@pytest.mark.asyncio
async def test_collect_fails_closed(monkeypatch, rule_on):
    client = MagicMock()
    client.get_request_media = AsyncMock(side_effect=ConnectionError("down"))
    monkeypatch.setattr(photo_rules, "get_media_client", lambda: client)
    with pytest.raises(PhotoFactsUnavailable):
        await photo_rules.collect_photo_facts(NUMBER)
    monkeypatch.setattr(photo_rules, "get_media_client", lambda: None)
    with pytest.raises(PhotoFactsUnavailable):
        await photo_rules.collect_photo_facts(NUMBER)


@pytest.mark.asyncio
async def test_facts_not_collected_when_rule_off_or_other_action(monkeypatch):
    boom = MagicMock(side_effect=AssertionError("media-service не должен вызываться"))
    monkeypatch.setattr(photo_rules, "get_media_client", boom)
    assert await photo_rules.photo_facts_for(COMPLETE, NUMBER) is None  # флаг выключен
    monkeypatch.setattr(settings, "PHOTO_RULES_ENABLED", True)
    cancel = ActionCommand("x", Action.CANCEL, {})
    assert await photo_rules.photo_facts_for(cancel, NUMBER) is None


# --- настройка PHOTO_RULES_FROM ---------------------------------------------

def test_parse_rules_from():
    assert _parse_utc_datetime("X", "  ") is None
    assert _parse_utc_datetime("X", "2026-12-10T09:00:00") == datetime(
        2026, 12, 10, 9, 0, tzinfo=timezone.utc)
    assert _parse_utc_datetime("X", "2026-12-10T09:00:00+05:00").utcoffset().seconds == 5 * 3600
    with pytest.raises(ValueError, match="X must be ISO 8601"):
        _parse_utc_datetime("X", "завтра")
