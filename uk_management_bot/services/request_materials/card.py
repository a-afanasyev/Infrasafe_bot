"""Карточка заявки для учётной панели (4.5, Р49/P5): без ФИО и телефона жителя.

Бухгалтеру и кладовщику заявка нужна как основание списания — что, где, кто делал,
когда сдано. Жителя в карточке нет; телефоны, вписанные в описание, маскируются.
"""
from __future__ import annotations

from sqlalchemy import select

from uk_management_bot.database.models.request import Request
from uk_management_bot.database.models.user import User
from uk_management_bot.utils.categories import get_category_display
from uk_management_bot.utils.pii import mask_phones
from uk_management_bot.utils.user_names import full_name

DESCRIPTION_MAX = 1000


async def request_card(session_factory, request_number: str) -> dict | None:
    async with session_factory() as db:
        row = (await db.execute(select(Request, User).outerjoin(User, User.id == Request.executor_id)
                                .where(Request.request_number == request_number))).first()
    if row is None:
        return None
    request, executor = row
    description = mask_phones(request.description or "")
    return {
        "request_number": request.request_number,
        "category": get_category_display(request.category, "ru"),
        "status": request.status,
        "address": request.address,
        "description": description[:DESCRIPTION_MAX],
        "executor_name": full_name(executor) if executor else None,
        "created_at": request.created_at,
        "executed_at": request.executed_at,
        "completed_at": request.completed_at,
    }
