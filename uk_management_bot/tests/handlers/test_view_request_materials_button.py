"""Кнопка «📦 Материалы» на РЕАЛЬНОЙ карточке заявки исполнителя.

Живая карточка строится инлайн в handlers/requests/listing.py::handle_view_request.
«Материалы v2» (2.5): кнопка — web_app на карточку TWA (корзина, обрезки, фото
материалов) и только при ACCOUNTING_MODE=live; склад v1 из бота убран.
"""
from contextlib import contextmanager
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from uk_management_bot.database.session import Base
from uk_management_bot.database.models.request import Request
from uk_management_bot.database.models.user import User
from uk_management_bot.handlers.requests import listing

EXECUTOR_TG = 6055402868


@pytest.fixture
def db(monkeypatch):
    monkeypatch.setattr(listing.settings, "ACCOUNTING_MODE", "live")
    monkeypatch.setattr(listing.settings, "FRONTEND_URL", "https://uk.example")
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()

    @contextmanager
    def fake_scope(_):
        yield session

    monkeypatch.setattr(listing, "_db_scope", fake_scope)
    monkeypatch.setattr(listing, "get_user_language", lambda *a, **k: "ru")
    yield session
    session.close()


def _seed(db, status="В работе", executor_id=1):
    user = User(id=1, telegram_id=EXECUTOR_TG, first_name="Exec",
                roles='["executor"]', active_role="executor", status="approved")
    db.add(user)
    db.flush()
    req = Request(request_number="260705-950", user_id=1, executor_id=executor_id,
                  category="electrics", status=status, description="тест",
                  urgency="medium", address="x",
                  created_at=datetime.now(timezone.utc),
                  is_returned=False, manager_confirmed=False)
    db.add(req)
    db.commit()
    return user, req


def _callback(number="260705-950"):
    cb = MagicMock()
    cb.data = f"view_request_{number}"
    cb.from_user.id = EXECUTOR_TG
    cb.answer = AsyncMock()
    cb.message = MagicMock()
    cb.message.edit_text = AsyncMock()
    cb.message.answer = AsyncMock()
    return cb


def _state():
    st = AsyncMock()
    st.get_data = AsyncMock(return_value={"my_requests_page": 1})
    return st


def _buttons(markup):
    return [b for row in markup.inline_keyboard for b in row]


@pytest.mark.asyncio
async def test_in_progress_card_opens_materials_in_twa(db):
    _seed(db, status="В работе", executor_id=1)
    cb = _callback()
    await listing.handle_view_request(cb, _state())

    cb.message.edit_text.assert_awaited_once()
    buttons = _buttons(cb.message.edit_text.await_args.kwargs["reply_markup"])
    urls = [b.web_app.url for b in buttons if b.web_app]
    assert "https://uk.example/uk/twa/exec/tasks/260705-950" in urls, urls
    cbs = [b.callback_data for b in buttons]
    assert not any((c or "").startswith("matissue_") for c in cbs)
    assert "executor_complete_260705-950" in cbs
    assert "executor_purchase_260705-950" in cbs


@pytest.mark.asyncio
async def test_no_materials_button_without_live_accounting(db, monkeypatch):
    monkeypatch.setattr(listing.settings, "ACCOUNTING_MODE", "prepare")
    _seed(db, status="В работе", executor_id=1)
    cb = _callback()
    await listing.handle_view_request(cb, _state())

    buttons = _buttons(cb.message.edit_text.await_args.kwargs["reply_markup"])
    assert not any(b.web_app and "/twa/exec/tasks/" in b.web_app.url for b in buttons)


@pytest.mark.asyncio
async def test_purchase_status_card_has_no_materials_button(db):
    """Кнопка только в статусе «В работе»."""
    _seed(db, status="Закуп", executor_id=1)
    cb = _callback()
    await listing.handle_view_request(cb, _state())

    buttons = _buttons(cb.message.edit_text.await_args.kwargs["reply_markup"])
    assert not any(b.web_app and "/twa/exec/tasks/" in b.web_app.url for b in buttons)
