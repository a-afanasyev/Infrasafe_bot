"""A12-P3-01: заблокированного инвайт в очередь одобрения не возвращает.

Раньше заблокированный исполнитель или житель по новому инвайту проходил анкету
и снова становился `pending` — блокировка снималась в обход разблокировки.
Теперь — отказ с текстом «аккаунт заблокирован», анкета не стартует, токен цел.
"""
import types
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from uk_management_bot.handlers import auth as auth_handlers
from uk_management_bot.utils.helpers import get_text


@pytest.mark.asyncio
@pytest.mark.parametrize("roles", ['["executor"]', '["applicant"]'])
async def test_blocked_user_invite_is_refused(roles):
    msg = MagicMock()
    msg.from_user.id = 7124503339
    msg.answer = AsyncMock()
    state = AsyncMock()
    inv = MagicMock()
    inv.validate_invite.return_value = {"role": "executor", "specialization": "plumber"}
    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = types.SimpleNamespace(
        id=5, telegram_id=7124503339, status="blocked", roles=roles, active_role="executor")

    with patch.object(auth_handlers, "InviteService", return_value=inv), \
         patch.object(auth_handlers.InviteRateLimiter, "is_allowed", AsyncMock(return_value=True)):
        verdict = await auth_handlers.start_invite_registration(msg, state, "invite_v1:t", "ru", _db=db)

    assert verdict == ("blocked", None)
    msg.answer.assert_awaited_once_with(get_text("auth.blocked", language="ru"))
    state.set_state.assert_not_awaited()
    for call in inv.validate_invite.call_args_list:  # только чтение — nonce не гашен
        assert "mark_used_by" not in call.kwargs
