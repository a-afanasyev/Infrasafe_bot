"""Себестоимость материалов заявок для аналитики: история склада v1 + учёт v2 (G3, 4.6).

Склад v1 удалён («Материалы v2», 2.8a), таблицы `material_issues`/`material_receipts`
остаются до 2.8b: история затрат считается по ним. При `ACCOUNTING_MODE=live` к ним
добавляется расход из сервиса учёта; сервис недоступен — аналитика не падает, v2 не
войдёт (в лог).
"""
import asyncio
import logging
from decimal import ROUND_HALF_UP, Decimal
from types import SimpleNamespace

from fastapi import HTTPException

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from uk_management_bot.config.settings import settings
from uk_management_bot.database.models.material import MaterialIssue, MaterialReceipt
from uk_management_bot.integrations.accounting_client import service_request

logger = logging.getLogger(__name__)
_MONEY = Decimal("0.01")
_CHUNK = 1000  # предел запроса сервиса
_TIMEOUT = 15.0  # на все пачки разом: аналитика ждёт сервис не дольше
# Сервис принимает только цифровой автор; 0 — не пользователь, а системная аналитика.
_ANALYTICS = SimpleNamespace(id=0, first_name="аналитика", last_name=None)


async def _fetch_v2(request_numbers: list[str]) -> dict[str, Decimal]:
    totals: dict[str, Decimal] = {}
    for i in range(0, len(request_numbers), _CHUNK):
        chunk = await service_request("POST", "/reports/request-costs", _ANALYTICS,
                                      json={"request_numbers": request_numbers[i:i + _CHUNK]})
        totals.update({number: Decimal(str(cost)) for number, cost in chunk.items()})
    return totals


async def _v2_costs(db: AsyncSession, request_numbers: list[str]) -> dict[str, Decimal]:
    """Расход v2 по заявкам. Заявка живёт в одной системе: код v1 удалён (2.8a), сторно v2
    касается только расходов v2 — суммы v1 и v2 складываются без двойного счёта."""
    if settings.ACCOUNTING_MODE != "live":
        return {}
    # Аналитика только читает; сессия без expire_on_commit — commit отпускает соединение пула
    # на время HTTP-запроса (до таймаута), объекты вызывающего остаются доступны.
    await db.commit()
    try:
        return await asyncio.wait_for(_fetch_v2(request_numbers), _TIMEOUT)
    except HTTPException as exc:
        logger.warning("себестоимость v2 не получена: %s", exc.detail)
    except asyncio.TimeoutError:
        logger.warning("себестоимость v2 не получена: таймаут %s с", _TIMEOUT)
    return {}


async def get_requests_material_costs(
    db: AsyncSession, request_numbers: list[str]
) -> dict[str, Decimal]:
    """{номер: сумма} — только расход `request`, сторнированные (есть surplus-партия
    с ``reversal_of_issue_id``) не входят. Заявки без расхода в ответ не попадают.
    """
    if not request_numbers:
        return {}
    totals = await _v2_costs(db, request_numbers)
    issues = (await db.execute(
        select(MaterialIssue.id, MaterialIssue.request_number, MaterialIssue.total_cost)
        .where(MaterialIssue.request_number.in_(request_numbers), MaterialIssue.doc_type == "request")
    )).all()
    if not issues:
        return {n: t.quantize(_MONEY, rounding=ROUND_HALF_UP) for n, t in totals.items()}
    reversed_ids = {row[0] for row in (await db.execute(
        select(MaterialReceipt.reversal_of_issue_id.distinct())
        .where(MaterialReceipt.reversal_of_issue_id.in_([i.id for i in issues]))
    )).all()}
    for issue_id, number, cost in issues:
        if issue_id not in reversed_ids:
            totals[number] = totals.get(number, Decimal("0")) + Decimal(str(cost))
    return {number: total.quantize(_MONEY, rounding=ROUND_HALF_UP) for number, total in totals.items()}
