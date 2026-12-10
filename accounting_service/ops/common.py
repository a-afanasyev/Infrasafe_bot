"""Общее для операций склада: ошибки, даты, блокировки, проводки, журнал.

Единый порядок блокировок (design, развилка 3) — период `FOR SHARE` →
склад `FOR SHARE` → партии `ORDER BY material_id, op_date, id FOR UPDATE`.
Любая транзакция сервиса берёт их только так, иначе взаимные блокировки.
"""
import os
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.orm import Session

from accounting_service.models import AuditLog, Batch, LedgerEntry, Material, Period, PostingRule, Warehouse

# ponytail: фиксированный UTC+5 — в Узбекистане нет перехода на летнее время;
# вынести в настройку, если появится площадка в другом поясе.
BUSINESS_TZ = timezone(timedelta(hours=5))

#: Стартовые правила проводок — пример из design (раздел 4). Бухгалтер правит их
#: до перевода в live; отходы, недостача и излишек заводятся им же (этапы 3–4).
DEFAULT_POSTING_RULES = (
    ("receipt", "purchase", "1010", "6010"),
    ("issue", "request", "2010", "1010"),
    ("issue", "object", "2010", "1010"),
    ("issue", "general", "2510", "1010"),
    ("issue", "waste", "2010", "1010"),
    # Инвентаризация (НСБУ: 5910 — недостачи и потери, 9390 — прочие доходы); счета подтверждает бухгалтер.
    ("issue", "shortage", "5910", "1010"),
    ("receipt", "surplus", "1010", "9390"),
)
DEFAULT_WAREHOUSE = "Основной склад"


@dataclass(eq=False)
class OpError(Exception):
    """Отказ операции: `code` уходит клиенту как машинная причина."""

    code: str
    message: str
    status: int = 422
    extra: dict = field(default_factory=dict)

    def detail(self) -> dict:
        return {"code": self.code, "message": self.message, **self.extra}


@dataclass(frozen=True)
class Actor:
    id: str
    name: str


def today() -> date:
    return datetime.now(BUSINESS_TZ).date()


#: Без даты запуска ввод задним числом ограничен годом: иначе опечатка в дате
#: заведёт строки периодов и проводки в давно прошедших месяцах.
DEFAULT_BACKDATE_DAYS = 366


def launch_date() -> date | None:
    """`ACCOUNTING_LAUNCH_DATE` площадки (Р40): раньше неё операций нет.
    Проверяется при старте (`create_app`): кривое значение не должно ронять
    каждую операцию."""
    raw = os.getenv("ACCOUNTING_LAUNCH_DATE", "").strip()
    return date.fromisoformat(raw) if raw else None


def check_op_date(op_date: date) -> None:
    """Дата операции: не в будущем и не раньше запуска площадки (развилка 2)."""
    if op_date > today():
        raise OpError("op_date_in_future", "дата операции позже сегодняшней")
    start = launch_date() or today() - timedelta(days=DEFAULT_BACKDATE_DAYS)
    if op_date < start:
        raise OpError("op_date_before_launch", f"учёт ведётся с {start.isoformat()}")


def _insert(db: Session, model):
    dialect = postgresql if db.get_bind().dialect.name == "postgresql" else sqlite
    return dialect.insert(model)


def lock_period(db: Session, op_date: date) -> Period:
    """Строка месяца `FOR SHARE`; закрытый месяц — отказ (K6).

    Месяц без строки перед закрытым (операций в нём не было) тоже закрыт:
    открытые месяцы — всегда сплошной хвост, на этом стоят порядок закрытия
    и пересборка. Порядок блокировок: месяц → склад → правила → партии."""
    month = op_date.replace(day=1)
    db.execute(_insert(db, Period).values(month=month, reopen_log=[]).on_conflict_do_nothing())
    period = db.execute(select(Period).where(Period.month == month).with_for_update(read=True)).scalar_one()
    if period.closed_at is not None or db.scalar(
            select(Period.id).where(Period.month > month, Period.closed_at.is_not(None)).limit(1)):
        raise OpError("period_closed", f"месяц {month:%m.%Y} закрыт", 409)
    return period


def is_period_open(db: Session, op_date: date) -> bool:
    period = db.execute(select(Period).where(Period.month == op_date.replace(day=1))).scalar_one_or_none()
    return period is None or period.closed_at is None


def lock_warehouse(db: Session, warehouse_id: int | None) -> Warehouse:
    """Склад `FOR SHARE`; идущая инвентаризация закрывает приход и расход."""
    query = select(Warehouse).where(Warehouse.is_active.is_(True))
    query = query.where(Warehouse.id == warehouse_id) if warehouse_id else query.order_by(Warehouse.id)
    warehouse = db.execute(query.limit(1).with_for_update(read=True)).scalar_one_or_none()
    if warehouse is None:
        raise OpError("warehouse_not_found", "склад не найден", 404)
    if warehouse.inventory_lock_id is not None:
        raise OpError("warehouse_locked", "на складе идёт инвентаризация", 409)
    return warehouse


def posting_rule(db: Session, op_type: str, purpose: str) -> PostingRule:
    rule = db.execute(select(PostingRule).where(  # FOR SHARE: смена правил и пересборка ждут (ledger.rules)
        PostingRule.op_type == op_type, PostingRule.purpose == purpose).with_for_update(read=True)).scalar_one_or_none()
    if rule is None:
        raise OpError("posting_rule_missing", f"нет правила проводки для {op_type}/{purpose}", 409)
    return rule


def add_entry(db: Session, rule: PostingRule | None, *, op_date: date, amount: Decimal, source_type: str,
              source_id: int, reversal_of: LedgerEntry | None = None, **analytics) -> LedgerEntry:
    """Проводка по правилу; сторно — те же счета наоборот со ссылкой на исходную."""
    if reversal_of is not None:
        debit, credit = reversal_of.credit, reversal_of.debit
    elif rule is not None:
        debit, credit = rule.debit, rule.credit
    else:
        raise ValueError("нужно правило или исходная проводка")
    entry = LedgerEntry(op_date=op_date, debit=debit, credit=credit, amount=amount, source_type=source_type,
                        source_id=source_id, reversal_of=reversal_of.id if reversal_of else None, **analytics)
    db.add(entry)
    return entry


def audit(db: Session, actor: Actor, action: str, payload: dict) -> None:
    db.add(AuditLog(action=action, actor_id=actor.id, actor_name=actor.name, payload=payload))


def ensure_defaults(db: Session) -> None:
    """Склад и стартовые правила проводок — один раз, на пустой базе.

    `ON CONFLICT DO NOTHING`: несколько воркеров стартуют одновременно, и
    второй не должен падать на уникальности. Правило, которое бухгалтер уже
    поменял, не перезаписывается — вставляются только отсутствующие пары
    (поэтому удалённая пара по умолчанию вернётся при следующем старте)."""
    if db.execute(select(Warehouse.id).limit(1)).first() is None:
        db.execute(_insert(db, Warehouse).values(name=DEFAULT_WAREHOUSE).on_conflict_do_nothing())
    db.execute(_insert(db, PostingRule).values([
        {"op_type": t, "purpose": p, "debit": d, "credit": c} for t, p, d, c in DEFAULT_POSTING_RULES
    ]).on_conflict_do_nothing())


def low_stock(db: Session, issued: dict[int, Decimal]) -> list[dict]:
    """5.1 (Р34): материалы, чей остаток (по всем складам) этим расходом опустился ниже минимума —
    до расхода был не ниже. Вызывать после flush расхода; уже лежавшие ниже минимума не повторяются."""
    if not issued:
        return []
    have = dict(db.execute(select(Batch.material_id, func.sum(Batch.qty_remaining))
                           .where(Batch.material_id.in_(list(issued))).group_by(Batch.material_id)).tuples().all())
    out = []
    for material in db.execute(select(Material).where(Material.id.in_(list(issued)),
                                                      Material.min_stock.is_not(None))).scalars():
        after = have.get(material.id) or Decimal(0)
        min_stock = material.min_stock or Decimal(0)  # NULL отсечён запросом
        if after < min_stock <= after + issued[material.id]:
            out.append({"material_id": material.id, "name": material.name, "unit": material.unit,
                        "qty": str(after), "min_stock": str(material.min_stock)})
    return out
