"""Аудит #15, бот: уведомление жителя (A15-02), чужая кнопка закрытия (A15-03), P3-02."""
from __future__ import annotations

import os
import subprocess
import sys
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from uk_management_bot.handlers.admin import actions
from uk_management_bot.handlers.executor_done import refusal_key
from uk_management_bot.handlers.requests import executor as ex
from uk_management_bot.utils.helpers import get_text

NUMBER = "261224-001"


def _state(**data):
    state = MagicMock()
    state.get_data = AsyncMock(return_value=data)
    state.clear = AsyncMock()
    return state


@pytest.fixture()
def notified(monkeypatch):
    """Раннер, сборка и обе отправки — заглушки; возвращает (dispatch, channel, поток раннера)."""
    outcome = SimpleNamespace(old_status="Новая", public_status="Отменена", post_commit_intents=("i",))
    seen = SimpleNamespace(dispatch=AsyncMock(), channel=AsyncMock(), thread=None, outcome=outcome)

    def run(*_a, **_k):
        seen.thread = threading.current_thread()
        return outcome

    monkeypatch.setattr("uk_management_bot.services.workflow_runner.run_command_sync", run)
    base = "uk_management_bot.services.workflow_notifications."
    monkeypatch.setattr(base + "send_notify_messages", seen.dispatch)
    monkeypatch.setattr(base + "send_channel_status_text", seen.channel)
    # Модуль сессий в наборе — заглушка conftest в sys.modules: путём-строкой её не найти.
    monkeypatch.setattr(sys.modules["uk_management_bot.database.session"], "run_db",
                        AsyncMock(side_effect=lambda unit: unit("сессия")), raising=False)
    monkeypatch.setattr(
        "uk_management_bot.handlers.request_acceptance._collect_status_change_notifications",
        lambda s, number, out, status: ([(s, number, out.post_commit_intents)], status))
    monkeypatch.setattr(actions, "can", lambda *a, **k: True, raising=False)
    monkeypatch.setattr(actions, "has_admin_access", lambda *a, **k: True, raising=False)
    return seen


@pytest.mark.asyncio
async def test_reject_by_bot_notifies_like_api(notified):
    db, message = MagicMock(), MagicMock()
    message.text = "Дубль"
    message.answer = AsyncMock()
    user = SimpleNamespace(id=5, first_name="М", last_name=None, username=None,
                           roles='["manager"]', telegram_id=1)
    with patch.object(actions, "close_prompt", AsyncMock()):
        await actions.handle_cancel_reason_text(
            message, _state(deny_request_number=NUMBER), db,
            roles=["manager"], active_role="manager", user=user)
    notified.dispatch.assert_awaited_once_with(message.bot, [("сессия", NUMBER, ("i",))])
    notified.channel.assert_awaited_once_with(message.bot, "Отменена", NUMBER)
    assert notified.thread is not threading.main_thread(), "раннер обязан идти в потоке (A15-04)"


@pytest.mark.asyncio
async def test_complete_by_bot_notifies_like_api(notified):
    db, callback = MagicMock(), MagicMock()
    callback.data = f"mgr_complete_{NUMBER}"
    callback.answer = AsyncMock()
    callback.message.edit_text = AsyncMock()
    await actions.handle_complete_request(
        callback, db, roles=["manager"], active_role="manager",
        user=SimpleNamespace(id=5, roles='["manager"]', telegram_id=1))
    notified.dispatch.assert_awaited_once_with(callback.bot, [("сессия", NUMBER, ("i",))])


@pytest.mark.asyncio
async def test_finish_button_of_other_request_is_refused():
    callback = MagicMock()
    callback.data = f"executor_finish_completion_{NUMBER}"
    callback.answer = AsyncMock()
    state = _state(executor_request_number="261224-002", completion_media=[{"file_id": "x"}])
    with patch.object(ex, "_db_scope"), patch.object(ex, "get_user_language", return_value="ru"), \
         patch.object(ex, "_run_executor_command") as run, \
         patch.object(ex, "RequestHandlerService") as service:
        await ex.executor_finish_completion(callback, state)
    callback.answer.assert_awaited_once_with(
        get_text("requests.completion_button_stale", language="ru"), show_alert=True)
    run.assert_not_called()
    service.return_value.get_request_by_number.assert_not_called()
    state.clear.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("raw, cleared", [
    ("ExecutorRequestStates:waiting_purchase_comment", True), ("RequestStates:description", False)])
async def test_cancel_button_leaves_executor_input(raw, cleared):
    from uk_management_bot.handlers.requests import listing

    callback, state = MagicMock(), _state()
    callback.data = f"view_request_{NUMBER}"
    callback.answer = AsyncMock()
    state.get_state = AsyncMock(return_value=raw)
    state.set_state = AsyncMock()
    with patch.object(listing, "_db_scope"), patch.object(listing, "get_user_language", return_value="ru"), \
         patch.object(listing, "RequestHandlerService") as service:
        service.return_value.get_request_by_number.return_value = None
        await listing.handle_view_request(callback, state)
    assert state.set_state.await_count == int(cleared)


@pytest.mark.parametrize("code, key", [
    ("photos_required:before", "executor_done.err_photos_required"),
    ("awaiting_stock", "executor_done.err_awaiting_stock"),
    ("что-то новое", "executor_done.err_generic"),
])
def test_refusal_reason_is_specific(code, key):
    assert refusal_key(code) == key
    for lang in ("ru", "uz"):
        assert get_text(key, language=lang) != key


def test_scheduler_survives_late_start():
    from uk_management_bot.utils.shift_scheduler import ShiftScheduler

    scheduler = ShiftScheduler(bot=MagicMock())
    assert scheduler.scheduler._job_defaults["misfire_grace_time"] >= 600


@pytest.mark.skipif(not os.environ.get("DATABASE_URL", "").startswith("postgresql"),
                    reason="лимит ожидания блокировки есть только у PostgreSQL")
def test_postgres_engines_limit_lock_wait():
    """Отдельный процесс: в наборе модуль сессий подменён заглушкой conftest."""
    code = """
import asyncio
from sqlalchemy import text
from uk_management_bot.database.session import AsyncSessionLocal, SessionLocal
with SessionLocal() as db:
    print(db.execute(text("SHOW lock_timeout")).scalar())
async def main():
    async with AsyncSessionLocal() as db:
        print((await db.execute(text("SHOW lock_timeout"))).scalar())
asyncio.run(main())
"""
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    # DEBUG пишет в stdout и сами запросы — считаем только строки ответа.
    assert out.stdout.splitlines().count("10s") == 2, out.stderr[-500:]
