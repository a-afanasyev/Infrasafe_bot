"""«Остаток ниже минимума» (5.1, Р34): тем, кто ведёт закупки (`accounting.purchases.manage`).

Сервис учёта отдаёт `low_stock` в ответе проведения расхода, инвентаризации или сторно прихода — только при
пересечении порога и не на повторе. Клиент сервиса (`integrations/accounting_client`) видит
поле в любом ответе и ставит рассылку в фон: проведение не ждёт Telegram. Best-effort.
"""
from __future__ import annotations

import asyncio
import html
import logging

from sqlalchemy import select

from uk_management_bot.authz.catalog import get_action
from uk_management_bot.authz.policy import can
from uk_management_bot.authz.store import effective_roles
from uk_management_bot.database.models.user import User
from uk_management_bot.database.roles_type import roles_contain
from uk_management_bot.utils.helpers import get_text

logger = logging.getLogger(__name__)

ACTION = "accounting.purchases.manage"
SEND_TIMEOUT = 10
MAX_ITEMS = 20
MAX_NAME = 60  # 20 строк × название — в пределах 4096 символов Telegram
_tasks: set[asyncio.Task] = set()  # держим ссылки, иначе фоновую задачу соберёт GC


def _line(item: dict) -> str:
    return (f"• {html.escape(str(item.get('name', ''))[:MAX_NAME])} — {html.escape(str(item.get('qty', '')))} "
            f"{html.escape(str(item.get('unit', '')))} (min {html.escape(str(item.get('min_stock', '')))})")


async def notify(session_factory, items: list[dict]) -> int:
    """Разослать получателям; число доставленных. Не бросает по получателю."""
    from uk_management_bot.services.notification_service import _get_shared_bot

    roles = effective_roles(get_action(ACTION))
    if not items or not roles:  # суперадмин мог снять действие со всех ролей
        return 0
    async with session_factory() as db:
        users = (await db.execute(select(User).where(
            User.status == "approved", User.telegram_id.is_not(None),
            roles_contain(User.roles, *roles)))).scalars().all()
    recipients = [u for u in users if can(u, ACTION)]
    if not recipients:
        return 0
    lines = "\n".join(_line(item) for item in items[:MAX_ITEMS])
    bot = _get_shared_bot()
    sent = 0
    for user in recipients:
        text = get_text("notifications.materials_low_stock", language=user.language or "ru", materials=lines)
        try:
            await bot.send_message(chat_id=user.telegram_id, text=text, parse_mode="HTML",
                                   request_timeout=SEND_TIMEOUT)
            sent += 1
        except Exception as exc:  # noqa: BLE001 — по получателю, best-effort
            logger.warning("low stock: tg=%s не отправлено: %s", user.telegram_id, type(exc).__name__)
    return sent


def schedule(items: list) -> None:
    """Из клиента сервиса: разослать в фоне, ответ проведения не задерживать."""
    if not isinstance(items, list) or not items:
        return
    from uk_management_bot.database.session import AsyncSessionLocal

    async def run() -> None:
        try:
            await notify(AsyncSessionLocal, [i for i in items if isinstance(i, dict)])
        except Exception as exc:  # noqa: BLE001 — уведомление best-effort, проведение уже прошло
            logger.warning("low stock: рассылка не удалась: %s", type(exc).__name__)

    task = asyncio.get_running_loop().create_task(run())
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
