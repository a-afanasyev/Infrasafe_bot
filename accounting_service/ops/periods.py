"""Закрытие и переоткрытие месяца (4.2, И13, K5, K6).

Закрытый месяц: операции с его датой отказываются (`lock_period`), проводки
защищает триггер БД. Закрытие и переоткрытие — по порядку: закрыть можно
месяц, перед которым все закрыты, переоткрыть — последний закрытый. Строку
месяца закрытие берёт `FOR UPDATE`, проведения — `FOR SHARE`: идущее
проведение закрытие ждёт, новое — получает отказ.

Условия ядра (заявки «ждёт склад», незавершённые posting, неразобранные
позиции) проверяет ядро до вызова; здесь — свои: инвентаризация, K5, порядок.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from accounting_service.models import Batch, Inventory, Period, PostingRule
from accounting_service.ops import ledger
from accounting_service.ops.common import Actor, OpError, _insert, audit, launch_date, today


def list_periods(db: Session) -> list[Period]:
    return list(db.scalars(select(Period).order_by(Period.month.desc())))


def k5(db: Session) -> tuple[Decimal, Decimal]:
    """Сальдо счёта склада по проводкам и сумма остатков партий — обязаны совпасть.
    Счёт склада — дебет правила прихода от поставщика. Сверка на сегодня, не на конец месяца."""
    # без FOR SHARE (`posting_rule`): закрытие держит месяц FOR UPDATE, а пересборка — правила FOR UPDATE
    # и ждёт месяц; блокировка правила здесь замкнула бы их друг на друга
    account = db.scalars(select(PostingRule.debit).where(PostingRule.op_type == "receipt",
                                                         PostingRule.purpose == "purchase")).one()
    balance = ledger._sums(db, account, today(), today())[None].closing
    stock = Decimal(db.scalar(select(func.coalesce(func.sum(Batch.amount_remaining), 0))) or 0)
    return balance, stock


def blockers(db: Session, month: date) -> list[dict]:
    """Что мешает закрыть месяц со стороны сервиса; пусто — можно."""
    start = month.replace(day=1)
    found: list[dict] = []
    if start >= today().replace(day=1):
        found.append({"code": "month_not_finished"})
    earlier = db.scalars(select(Period.month).where(Period.month < start, Period.closed_at.is_(None))
                         .order_by(Period.month)).all()
    if earlier:
        found.append({"code": "previous_period_open", "month": earlier[0].isoformat()})
    if db.scalar(select(func.count(Inventory.id)).where(Inventory.status == "counting")):
        found.append({"code": "inventory_in_progress"})
    balance, stock = k5(db)
    if balance != stock:
        found.append({"code": "k5_mismatch", "ledger": str(balance), "stock": str(stock)})
    return found


def _locked(db: Session, month: date) -> Period:
    """Все строки месяцев `FOR UPDATE` по порядку: закрытие и переоткрытие разных
    месяцев иначе разминулись бы (M открыт, M+1 закрыт). Проведения держат одну строку."""
    db.execute(_insert(db, Period).values(month=month, reopen_log=[]).on_conflict_do_nothing())
    rows = db.scalars(select(Period).order_by(Period.month).with_for_update()).all()
    return next(p for p in rows if p.month == month)


def close(db: Session, actor: Actor, month: date) -> Period:
    start = month.replace(day=1)
    launch = launch_date()
    if launch and start < launch.replace(day=1):
        raise OpError("validation", "месяц раньше запуска учёта на площадке")
    period = _locked(db, start)
    if period.closed_at is not None:
        raise OpError("already_closed", f"месяц {start:%m.%Y} уже закрыт", 409)
    found = blockers(db, start)
    if found:
        raise OpError("period_blocked", f"месяц {start:%m.%Y} закрыть нельзя", 409, {"blockers": found})
    period.closed_at, period.closed_by = datetime.now(timezone.utc), actor.name[:64]
    audit(db, actor, "period.closed", {"month": start.isoformat()})
    return period


def reopen(db: Session, actor: Actor, month: date, reason: str) -> Period:
    start = month.replace(day=1)
    period = _locked(db, start)
    if period.closed_at is None:
        raise OpError("period_open", f"месяц {start:%m.%Y} не закрыт", 409)
    if db.scalar(select(Period.id).where(Period.month > start, Period.closed_at.is_not(None)).limit(1)):
        raise OpError("later_period_closed", "сначала переоткройте более поздний месяц", 409)
    period.reopen_log = [*period.reopen_log, {"at": datetime.now(timezone.utc).isoformat(), "by": actor.name,
                                              "reason": reason, "closed_by": period.closed_by}]
    period.closed_at, period.closed_by = None, None
    audit(db, actor, "period.reopened", {"month": start.isoformat(), "reason": reason})
    return period
