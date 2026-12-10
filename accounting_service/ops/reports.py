"""Отчёты (4.6): оборотная ведомость (G1), расход в разрезах (G2), себестоимость заявок (G3).

Приход = партии по своей дате, минус партии сторнированного прихода на дату сторно (у сторно
своих партий нет). Расход = списания, минус сторно списаний на дату сторно. Остаток на начало —
то же до даты «с»; конец = начало + приход − расход (сходится с остатком склада на сегодня).
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session, aliased

from accounting_service.models import Batch, Issue, Material, MaterialCategory, ReceiptDoc
from accounting_service.ops.ledger import _check_range

_ZERO = Decimal(0)


def _inflow(db: Session, before: date | None, start: date | None) -> dict[int, tuple[Decimal, Decimal]]:
    """{material: (qty, amount)} прихода в [start, before) — границы по желанию."""
    def window(column):
        conds = []
        if start is not None:
            conds.append(column >= start)
        if before is not None:
            conds.append(column < before)
        return conds

    result: dict[int, list[Decimal]] = defaultdict(lambda: [_ZERO, _ZERO])
    for material_id, qty, amount in db.execute(
            select(Batch.material_id, func.sum(Batch.qty), func.sum(Batch.total_amount))
            .where(*window(Batch.op_date)).group_by(Batch.material_id)):
        result[material_id][0] += qty
        result[material_id][1] += amount
    reversal = aliased(ReceiptDoc)
    for material_id, qty, amount in db.execute(
            select(Batch.material_id, func.sum(Batch.qty), func.sum(Batch.total_amount))
            .join(reversal, reversal.reversal_of_doc_id == Batch.receipt_doc_id)
            .where(*window(reversal.doc_date)).group_by(Batch.material_id)):
        result[material_id][0] -= qty
        result[material_id][1] -= amount
    return {k: (v[0], v[1]) for k, v in result.items()}


def _outflow(db: Session, before: date | None, start: date | None) -> dict[int, tuple[Decimal, Decimal]]:
    sign = case((Issue.reversal_of_issue_id.is_(None), 1), else_=-1)
    query = select(Issue.material_id, func.sum(sign * Issue.qty), func.sum(sign * Issue.total_cost))
    if start is not None:
        query = query.where(Issue.op_date >= start)
    if before is not None:
        query = query.where(Issue.op_date < before)
    return {m: (q, a) for m, q, a in db.execute(query.group_by(Issue.material_id))}


def turnover(db: Session, date_from: date, date_to: date) -> list[dict]:
    """G1: по материалу — начало, приход, расход, конец (количество и сумма)."""
    # ponytail: начало — агрегат всей истории до «с» (линейно от объёма); при росте брать сальдо
    # закрытого месяца из регистров.
    _check_range(date_from, date_to)
    end = date.fromordinal(date_to.toordinal() + 1)
    opening_in, opening_out = _inflow(db, date_from, None), _outflow(db, date_from, None)
    period_in, period_out = _inflow(db, end, date_from), _outflow(db, end, date_from)
    ids = set(opening_in) | set(opening_out) | set(period_in) | set(period_out)
    materials = {m.id: m for m in db.execute(select(Material).where(Material.id.in_(ids))).scalars()} if ids else {}
    rows = []
    for material_id in sorted(ids, key=lambda i: (materials[i].name, i)):
        get = lambda d: d.get(material_id, (_ZERO, _ZERO))  # noqa: E731
        open_qty = get(opening_in)[0] - get(opening_out)[0]
        open_amount = get(opening_in)[1] - get(opening_out)[1]
        in_qty, in_amount = get(period_in)
        out_qty, out_amount = get(period_out)
        if not any((open_qty, open_amount, in_qty, in_amount, out_qty, out_amount)):
            continue
        material = materials[material_id]
        rows.append({
            "material_id": material_id, "material": material.name, "unit": material.unit,
            "opening_qty": open_qty, "opening_amount": open_amount,
            "in_qty": in_qty, "in_amount": in_amount, "out_qty": out_qty, "out_amount": out_amount,
            "closing_qty": open_qty + in_qty - out_qty, "closing_amount": open_amount + in_amount - out_amount,
        })
    return rows


def _group_key(group: str):
    if group == "object":
        return func.coalesce(Issue.building_name, Issue.yard_name)  # нет ни дома, ни двора — «—»
    if group == "executor":
        return Issue.executor_name  # не actor_name: сторно делает другой человек — строки бы не сошлись
    if group == "category":
        return MaterialCategory.name
    return Issue.doc_type


def consumption(db: Session, date_from: date, date_to: date, group: str) -> list[dict]:
    """G2: расход за период (за вычетом сторно) по объекту, исполнителю, категории или виду."""
    _check_range(date_from, date_to)
    sign = case((Issue.reversal_of_issue_id.is_(None), 1), else_=-1)
    key = _group_key(group).label("key")
    original = case((Issue.reversal_of_issue_id.is_(None), Issue.request_number))  # сторно не считаем заявкой
    query = (select(key, func.sum(sign * Issue.total_cost), func.count(func.distinct(original)))
             .where(Issue.op_date >= date_from, Issue.op_date <= date_to))
    if group == "category":
        query = (query.join(Material, Material.id == Issue.material_id)
                 .join(MaterialCategory, MaterialCategory.id == Material.category_id))
    rows = [{"key": k or "—", "amount": amount, "requests": requests}
            for k, amount, requests in db.execute(query.group_by(key))]
    return sorted((r for r in rows if r["amount"]), key=lambda r: (-r["amount"], r["key"]))


def request_costs(db: Session, request_numbers: list[str]) -> dict[str, Decimal]:
    """G3: себестоимость материалов заявок (расход `request` за вычетом сторно)."""
    sign = case((Issue.reversal_of_issue_id.is_(None), 1), else_=-1)
    rows = db.execute(select(Issue.request_number, func.sum(sign * Issue.total_cost))
                      .where(Issue.request_number.in_(request_numbers), Issue.doc_type == "request")
                      .group_by(Issue.request_number))
    return {number: amount for number, amount in rows if amount}


def executor_signals(db: Session, date_from: date, date_to: date) -> list[dict]:
    """H2 (5.2): по исполнителю — расход, из него отходы, списания без заявки и из них без фото.
    Фото списаний по заявке — в самой заявке (Р6), поэтому «без фото» считается по остальным."""
    _check_range(date_from, date_to)
    sign = case((Issue.reversal_of_issue_id.is_(None), 1), else_=-1)
    who = func.coalesce(Issue.executor_name, Issue.actor_name).label("who")
    waste = case((Issue.doc_type == "waste", Issue.total_cost), else_=0)
    own = case((Issue.doc_type != "request", 1), else_=0)
    original = aliased(Issue)  # строка сторно не несёт no_photo_reason — берём у исходной
    no_photo = case((func.coalesce(original.no_photo_reason, Issue.no_photo_reason).is_not(None), 1), else_=0)
    rows = db.execute(select(who, func.sum(sign * Issue.total_cost), func.sum(sign * waste),
                             func.sum(sign * own), func.sum(sign * no_photo))
                      .outerjoin(original, original.id == Issue.reversal_of_issue_id)
                      .where(Issue.op_date >= date_from, Issue.op_date <= date_to, Issue.doc_type != "shortage")
                      .group_by(who))
    out = [{"executor": k or "—", "amount": amount, "waste_amount": waste_amount, "own_issues": own_issues,
            "no_photo_issues": no_photo_issues} for k, amount, waste_amount, own_issues, no_photo_issues in rows]
    return sorted((r for r in out if r["amount"] or r["own_issues"]), key=lambda r: (-r["amount"], r["executor"]))
