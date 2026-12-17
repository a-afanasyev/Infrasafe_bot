"""A12-P3-01: инвайт на роль manager, выпущенный через бота, уведомляет суперадминов.

В дашборде так уже было (`api/shifts/router/employees.py` → `record_manager_grant`);
бот выпускал такой инвайт молча. Best-effort: сбой отправки не отменяет инвайт.
"""
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from uk_management_bot.handlers.admin import invites


def _callback():
    cb = MagicMock()
    cb.from_user.id = 777
    cb.from_user.full_name = "Админ"
    cb.answer = AsyncMock()
    cb.message.edit_text = AsyncMock()
    cb.message.answer = AsyncMock()
    cb.bot.send_message = AsyncMock()
    return cb


def _state(role):
    state = MagicMock()
    state.get_data = AsyncMock(return_value={"role": role, "specialization": "", "expiry_hours": 24})
    state.clear = AsyncMock()
    return state


async def _run(cb, role, admins=(11, 22)):
    service = MagicMock()
    service.generate_invite.return_value = "tok"
    with patch.object(invites, "has_admin_access", return_value=True), \
         patch.object(invites, "InviteService", return_value=service), \
         patch("uk_management_bot.config.settings.settings.ADMIN_USER_IDS", list(admins)):
        await invites.handle_invite_confirmation(cb, _state(role), db=MagicMock(), language="ru")
    return service


@pytest.mark.asyncio
async def test_manager_invite_notifies_each_superadmin():
    cb = _callback()
    await _run(cb, "manager")
    sent = cb.bot.send_message.await_args_list
    assert [c.args[0] for c in sent] == [11, 22]
    assert "manager" in sent[0].args[1] and "777" in sent[0].args[1]
    assert "tok" not in sent[0].args[1], "токен инвайта суперадминам не пересылаем"


@pytest.mark.asyncio
async def test_executor_invite_does_not_notify():
    cb = _callback()
    await _run(cb, "executor")
    cb.bot.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_notify_failure_does_not_break_invite():
    cb = _callback()
    cb.bot.send_message = AsyncMock(side_effect=RuntimeError("blocked"))
    await _run(cb, "manager")
    cb.message.edit_text.assert_awaited()  # инвайт показан, несмотря на сбой уведомления
