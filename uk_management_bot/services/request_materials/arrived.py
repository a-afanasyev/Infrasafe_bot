"""«Материалы по заявке поступили» (D5): приход по закупке → мастеру заявки.

Строки закупки из потребности заявки несут `source_kind='request'` и номер
заявки в `source_ref`. `source_ref` пишет клиент инженера, поэтому заявка
получает сообщение, только если у неё есть строка потребности (`kind=need`) с
этим материалом. Мастеру незакрытой заявки — одно сообщение со списком
пришедших позиций и кнопкой карточки в TWA. Каждый частичный приход шлёт снова.
Best-effort: сбой доставки приход не трогает.
"""
from __future__ import annotations

import html
import logging

from sqlalchemy import select

from uk_management_bot.database.models.request import Request
from uk_management_bot.database.models.request_material import RequestMaterialLine
from uk_management_bot.database.models.user import User
from uk_management_bot.services.request_materials.lines import EDITABLE_STATUSES
from uk_management_bot.utils.helpers import get_text
from uk_management_bot.utils.twa_links import executor_task_open_markup
from uk_management_bot.utils.workflow_predicates import status_in_clause

logger = logging.getLogger(__name__)

SEND_TIMEOUT = 10
MAX_NAMES = 10


def arrived_by_request(purchase: dict, material_ids: set[int]) -> dict[str, dict[int, str]]:
    """Номер заявки → {материал: название} пришедших позиций, заявленных под неё в закупке."""
    out: dict[str, dict[int, str]] = {}
    for line in purchase.get("lines") or []:
        if line.get("source_kind") == "request" and line.get("source_ref") and line.get("material_id") in material_ids:
            out.setdefault(line["source_ref"], {})[line["material_id"]] = line["material_name"]
    return out


def _names(names: list[str]) -> str:
    rest = len(names) - MAX_NAMES
    return ", ".join(names[:MAX_NAMES]) + (f" (+{rest})" if rest > 0 else "")


async def notify(session_factory, purchase: dict, material_ids: set[int]) -> int:
    """Разослать мастерам; возвращает число доставленных сообщений. Не бросает по получателю."""
    from uk_management_bot.services.notification_service import _get_shared_bot

    by_request = arrived_by_request(purchase, material_ids)
    if not by_request:
        return 0
    async with session_factory() as db:
        needs = set((await db.execute(
            select(RequestMaterialLine.request_number, RequestMaterialLine.material_id).where(
                RequestMaterialLine.request_number.in_(list(by_request)), RequestMaterialLine.kind == "need",
                RequestMaterialLine.material_id.in_(list(material_ids))))).all())
        rows = (await db.execute(
            select(Request.request_number, User.telegram_id, User.language)
            .join(User, User.id == Request.executor_id)
            .where(Request.request_number.in_(list(by_request)), status_in_clause(EDITABLE_STATUSES),
                   User.status == "approved"))).all()
    bot = _get_shared_bot()
    sent = 0
    for number, telegram_id, language in rows:
        names = [name for material_id, name in by_request[number].items() if (number, material_id) in needs]
        if not names:
            continue  # номер в закупке есть, а такой потребности у заявки нет
        lang = language or "ru"
        text = get_text("notifications.materials_arrived", language=lang,
                        request_number=html.escape(number), materials=html.escape(_names(names)))
        try:
            await bot.send_message(chat_id=telegram_id, text=text, parse_mode="HTML",
                                   reply_markup=executor_task_open_markup(number, lang), request_timeout=SEND_TIMEOUT)
            sent += 1
        except Exception as exc:  # noqa: BLE001 — по получателю, best-effort
            logger.warning("materials arrived %s: tg=%s не отправлено: %s", number, telegram_id, type(exc).__name__)
    return sent
