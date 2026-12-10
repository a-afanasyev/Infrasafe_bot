"""Материальная бухгалтерия (4.1): правила проводок, пересборка открытого месяца, регистры.

Проводка — производная от операции: счета берутся из правила «тип операции ×
назначение», сторно — счета исходной проводки наоборот. Поэтому пересборка
открытого месяца по текущим правилам детерминирована: повтор ничего не меняет.
Суммы не пересобираются — их задаёт операция (FIFO), не правило.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session

from accounting_service.core.fifo import money
from accounting_service.models import Batch, Issue, LedgerEntry, Material, PostingRule, ReceiptDoc
from accounting_service.ops.common import Actor, OpError, audit, lock_period, today
from accounting_service.ops.issues import _purpose

ACCOUNT = re.compile(r"^\d{4,10}$")
MAX_RANGE_DAYS = 366
JOURNAL_LIMIT = 500
CARD_LIMIT = 2000


def rules(db: Session, lock: bool = False) -> list[PostingRule]:
    """`lock` — все правила `FOR UPDATE`: проведение читает своё правило `FOR SHARE`
    (`common.posting_rule`), поэтому смена правил и пересборка ждут идущие проведения,
    а новые проведения ждут их — смешанных счетов не остаётся."""
    query = select(PostingRule).order_by(PostingRule.op_type, PostingRule.purpose)
    return list(db.scalars(query.with_for_update() if lock else query))


def set_rule(db: Session, actor: Actor, rule_id: int, debit: str, credit: str) -> PostingRule:
    """Пары «тип × назначение» задаёт код; бухгалтер меняет только счета.
    Уже записанные проводки меняет пересборка открытого месяца (`rebuild`)."""
    if not (ACCOUNT.match(debit) and ACCOUNT.match(credit)) or debit == credit:
        raise OpError("validation", "счёт — от 4 до 10 цифр, дебет и кредит разные")
    rule = next((r for r in rules(db, lock=True) if r.id == rule_id), None)
    if rule is None:
        raise OpError("rule_not_found", "правило не найдено", 404)
    audit(db, actor, "posting_rule.changed", {"rule_id": rule.id, "op_type": rule.op_type, "purpose": rule.purpose,
                                               "from": [rule.debit, rule.credit], "to": [debit, credit]})
    rule.debit, rule.credit = debit, credit
    return rule


def _rule_key(db: Session, entry: LedgerEntry) -> tuple[str, str]:
    if entry.source_type == "receipt":
        batch = db.get_one(Batch, entry.source_id)
        return "receipt", db.get_one(ReceiptDoc, batch.receipt_doc_id).doc_type
    if entry.source_type == "issue":
        issue = db.get_one(Issue, entry.source_id)
        return "issue", _purpose({"doc_type": issue.doc_type, "object_kind": issue.object_kind})
    raise ValueError(f"неизвестный источник проводки: {entry.source_type}")


def rebuild(db: Session, actor: Actor, month: date) -> int:
    """Пересчитать счета проводок с начала месяца `month` и до сегодня по текущим правилам;
    → сколько изменилось.

    До сегодня, а не только месяц: сторно в следующем месяце ссылается на
    проводку этого и обязано идти за ней. Открытые месяцы — сплошной хвост
    (`lock_period`), так что все месяцы с этого открыты."""
    start = month.replace(day=1)
    if start > today():
        raise OpError("validation", "месяц ещё не начался")
    lock_period(db, start)  # закрыт этот или более поздний месяц → period_closed
    by_key = {(r.op_type, r.purpose): r for r in rules(db, lock=True)}
    changed = 0
    # ponytail: запрос на проводку (партия, документ, списание) — тысячи строк в месяц терпимо; JOIN, если упрёмся.
    entries = db.scalars(select(LedgerEntry).where(LedgerEntry.op_date >= start)
                         .order_by(LedgerEntry.id).with_for_update())
    for entry in entries:  # исходная раньше своего сторно (id растут), сторно видит новые счета
        if entry.reversal_of is not None:
            original = db.get_one(LedgerEntry, entry.reversal_of)
            accounts = (original.credit, original.debit)
        else:
            rule = by_key.get(_rule_key(db, entry))
            if rule is None:
                raise OpError("posting_rule_missing", "нет правила проводки для операции", 409)
            accounts = (rule.debit, rule.credit)
        if (entry.debit, entry.credit) != accounts:
            entry.debit, entry.credit = accounts
            changed += 1
    db.flush()
    audit(db, actor, "ledger.rebuilt", {"month": start.isoformat(), "changed": changed})
    return changed


def _check_range(date_from: date, date_to: date) -> None:
    if date_from > date_to or (date_to - date_from).days > MAX_RANGE_DAYS:
        raise OpError("validation", f"период — от начала к концу, не длиннее {MAX_RANGE_DAYS} дней")


def _check_account(account: str) -> None:
    if not ACCOUNT.match(account):
        raise OpError("validation", "счёт — от 4 до 10 цифр")


def _entry_row(entry: LedgerEntry, material_name: str | None) -> dict:
    return {c: getattr(entry, c) for c in (
        "id", "op_date", "debit", "credit", "amount", "source_type", "source_id", "material_id", "warehouse_id",
        "supplier_id", "request_number", "yard_name", "building_name", "reversal_of")} | {
        "material_name": material_name}


def _entries(db: Session, date_from: date, date_to: date, account: str | None, offset: int, limit: int):
    query = (select(LedgerEntry, Material.name).outerjoin(Material, Material.id == LedgerEntry.material_id)
             .where(LedgerEntry.op_date >= date_from, LedgerEntry.op_date <= date_to))
    if account:
        query = query.where(or_(LedgerEntry.debit == account, LedgerEntry.credit == account))
    rows = db.execute(query.order_by(LedgerEntry.op_date, LedgerEntry.id).offset(offset).limit(limit + 1)).all()
    return [_entry_row(e, name) for e, name in rows[:limit]], len(rows) > limit


def journal(db: Session, date_from: date, date_to: date, account: str | None = None, offset: int = 0) -> dict:
    _check_range(date_from, date_to)
    if account:
        _check_account(account)
    rows, more = _entries(db, date_from, date_to, account, offset, JOURNAL_LIMIT)
    return {"entries": rows, "has_more": more}


@dataclass(frozen=True)
class _Sums:
    opening: Decimal
    debit: Decimal
    credit: Decimal

    @property
    def closing(self) -> Decimal:
        return self.opening + self.debit - self.credit


def _sums(db: Session, account: str, date_from: date, date_to: date, group_by=None) -> dict:
    """Сальдо на начало и обороты по счёту (дебетовое сальдо — плюс)."""
    def signed(where):
        return func.coalesce(func.sum(case(
            (and_(where, LedgerEntry.debit == account), LedgerEntry.amount),
            (and_(where, LedgerEntry.credit == account), -LedgerEntry.amount), else_=0)), 0)

    in_range = and_(LedgerEntry.op_date >= date_from, LedgerEntry.op_date <= date_to)
    columns = [signed(LedgerEntry.op_date < date_from),
               func.coalesce(func.sum(case((and_(in_range, LedgerEntry.debit == account), LedgerEntry.amount),
                                           else_=0)), 0),
               func.coalesce(func.sum(case((and_(in_range, LedgerEntry.credit == account), LedgerEntry.amount),
                                           else_=0)), 0)]
    query = select(*([group_by] if group_by is not None else []), *columns).where(
        LedgerEntry.op_date <= date_to, or_(LedgerEntry.debit == account, LedgerEntry.credit == account))
    if group_by is not None:
        return {row[0]: _Sums(*(Decimal(v) for v in row[1:])) for row in db.execute(query.group_by(group_by))}
    return {None: _Sums(*(Decimal(v) for v in db.execute(query).one()))}


def _sums_out(s: _Sums) -> dict:
    return {k: money(getattr(s, k)) for k in ("opening", "debit", "credit", "closing")}


def account_card(db: Session, account: str, date_from: date, date_to: date) -> dict:
    """Карточка счёта: сальдо на начало, проводки периода, обороты, сальдо на конец."""
    _check_account(account)
    _check_range(date_from, date_to)
    rows, more = _entries(db, date_from, date_to, account, 0, CARD_LIMIT)
    return {"account": account, **_sums_out(_sums(db, account, date_from, date_to)[None]),
            "entries": rows, "truncated": more}


def balance_by_material(db: Session, account: str, date_from: date, date_to: date) -> dict:
    """Оборотно-сальдовая по счёту в разрезе материалов (по 1010 — по складу).
    ponytail: только суммы; количества — из партий, когда понадобятся в ОСВ."""
    _check_account(account)
    _check_range(date_from, date_to)
    sums = _sums(db, account, date_from, date_to, group_by=LedgerEntry.material_id)
    names = dict(db.execute(select(Material.id, Material.name).where(
        Material.id.in_([mid for mid in sums if mid is not None]))).tuples().all())
    rows = [{"material_id": mid, "material_name": names.get(mid), **_sums_out(s)}
            for mid, s in sorted(sums.items(), key=lambda kv: (names.get(kv[0]) or "", kv[0] or 0))
            if s.opening or s.debit or s.credit]
    total = _Sums(*(sum((getattr(s, f) for s in sums.values()), Decimal(0)) for f in ("opening", "debit", "credit")))
    return {"account": account, "rows": rows, "total": _sums_out(total)}
