"""Себестоимость материалов заявок для аналитики — по таблицам склада v1.

Склад v1 удалён («Материалы v2», 2.8a), таблицы `material_issues`/`material_receipts`
остаются до 2.8b: история затрат в аналитике считается по ним.
"""
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from uk_management_bot.database.models.material import MaterialIssue, MaterialReceipt

_MONEY = Decimal("0.01")


async def get_requests_material_costs(
    db: AsyncSession, request_numbers: list[str]
) -> dict[str, Decimal]:
    """{номер: сумма} — только расход `request`, сторнированные (есть surplus-партия
    с ``reversal_of_issue_id``) не входят. Заявки без расхода в ответ не попадают.
    """
    if not request_numbers:
        return {}
    issues = (await db.execute(
        select(MaterialIssue.id, MaterialIssue.request_number, MaterialIssue.total_cost)
        .where(MaterialIssue.request_number.in_(request_numbers), MaterialIssue.doc_type == "request")
    )).all()
    if not issues:
        return {}
    reversed_ids = {row[0] for row in (await db.execute(
        select(MaterialReceipt.reversal_of_issue_id.distinct())
        .where(MaterialReceipt.reversal_of_issue_id.in_([i.id for i in issues]))
    )).all()}
    totals: dict[str, Decimal] = {}
    for issue_id, number, cost in issues:
        if issue_id not in reversed_ids:
            totals[number] = totals.get(number, Decimal("0")) + Decimal(str(cost))
    return {number: total.quantize(_MONEY, rounding=ROUND_HALF_UP) for number, total in totals.items()}
