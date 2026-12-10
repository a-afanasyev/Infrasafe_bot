"""Инвентаризация по протоколу design 4.1.

Старт — склад `FOR UPDATE`, `inventory_lock_id`: приход и расход закрыты
(`lock_warehouse`). Ведомость — учётный остаток по каждому активному материалу.
Проведение: ядро передаёт внесённое в незакрытые заявки (И14), сличение
`ожидаемое = учётное − в заявках`; недостача списывается (`shortage`), излишек
приходуется только по решению бухгалтера с ценой (И12), иначе «старые запасы».
Снятие блокировки менеджером (Р54) — ведомость `aborted`.
"""
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from sqlalchemy import select
from sqlalchemy.orm import Session

from accounting_service.core.fifo import (
    MAX_AMOUNT, BatchView, InsufficientStockError, ValidationError, allocate_fifo, money, parse_amount, total_cost,
    unit_price,
)
from accounting_service.models import (
    Batch, Inventory, InventoryLine, Issue, IssueAllocation, Material, ReceiptDoc, Warehouse,
)
from accounting_service.ops.catalog import stock
from accounting_service.ops.common import (Actor, OpError, add_entry, audit, lock_period, low_stock, posting_rule,
                                           today)

MAX_QTY = Decimal("999999999.999")


def _fact(value, material: Material) -> Decimal:
    """Факт подсчёта: ноль допустим (в отличие от операций), шаг 0.001."""
    try:
        qty = Decimal(str(value))
        ok = qty.is_finite() and 0 <= qty <= MAX_QTY and qty == qty.quantize(Decimal("0.001"))
    except (InvalidOperation, ValueError, TypeError):
        ok = False
    if not ok or (material.is_integer and qty != qty.to_integral_value()):
        raise OpError("validation", f"{material.name}: факт — число от 0, шаг 0.001"
                      f"{', целое' if material.is_integer else ''}", extra={"material_id": material.id})
    return qty


def _warehouse(db: Session, warehouse_id: int | None) -> Warehouse:
    query = select(Warehouse).where(Warehouse.is_active.is_(True))
    query = query.where(Warehouse.id == warehouse_id) if warehouse_id else query.order_by(Warehouse.id)
    warehouse = db.execute(query.limit(1).with_for_update()).scalar_one_or_none()
    if warehouse is None:
        raise OpError("warehouse_not_found", "склад не найден", 404)
    return warehouse


def _counting(db: Session, inventory_id: int) -> tuple[Inventory, Warehouse]:
    inventory = db.get(Inventory, inventory_id)
    if inventory is None:
        raise OpError("not_found", "ведомость не найдена", 404)
    warehouse = _warehouse(db, inventory.warehouse_id)  # порядок блокировок: склад, затем ведомость
    db.refresh(inventory, with_for_update=True)
    if inventory.status != "counting" or warehouse.inventory_lock_id != inventory.id:
        raise OpError("inventory_closed", "ведомость уже проведена или отменена", 409)
    return inventory, warehouse


def start(db: Session, actor: Actor, warehouse_id: int | None = None) -> Inventory:
    warehouse = _warehouse(db, warehouse_id)
    if warehouse.inventory_lock_id is not None:
        raise OpError("inventory_in_progress", "на складе уже идёт инвентаризация", 409)
    inventory = Inventory(warehouse_id=warehouse.id, status="counting", started_by=actor.id,
                          started_by_name=actor.name)
    db.add(inventory)
    db.flush()
    warehouse.inventory_lock_id = inventory.id
    book = stock(db, warehouse.id)
    materials = db.execute(select(Material).where(
        (Material.is_active.is_(True)) | Material.id.in_(list(book))).order_by(Material.id)).scalars()
    db.add_all(InventoryLine(inventory_id=inventory.id, material_id=m.id,
                             qty_book=book.get(m.id, (Decimal(0), Decimal(0)))[0]) for m in materials)
    audit(db, actor, "inventory.started", {"inventory_id": inventory.id, "warehouse_id": warehouse.id})
    return inventory


def set_facts(db: Session, actor: Actor, inventory_id: int, facts: list[dict]) -> Inventory:
    inventory, _ = _counting(db, inventory_id)
    lines = {line.material_id: line for line in _lines(db, inventory.id)}
    materials = _materials(db, inventory.id)
    for fact in facts:
        line = lines.get(fact["material_id"])
        if line is None:
            raise OpError("not_in_inventory", "материала нет в ведомости", 404, {"material_id": fact["material_id"]})
        line.qty_fact = None if fact["qty_fact"] is None else _fact(fact["qty_fact"], materials[line.material_id])
    audit(db, actor, "inventory.counted", {"inventory_id": inventory.id, "lines": len(facts)})
    return inventory


def _materials(db: Session, inventory_id: int) -> dict[int, Material]:
    return {m.id: m for m in db.execute(select(Material).where(Material.id.in_(
        select(InventoryLine.material_id).where(InventoryLine.inventory_id == inventory_id)))).scalars()}


def _lines(db: Session, inventory_id: int) -> list[InventoryLine]:
    return list(db.execute(select(InventoryLine).where(InventoryLine.inventory_id == inventory_id)
                           .order_by(InventoryLine.material_id)).scalars())


def _shortage(db: Session, actor: Actor, inventory: Inventory, material: Material, qty: Decimal, op_date) -> None:
    batches = list(db.execute(select(Batch).where(
        Batch.warehouse_id == inventory.warehouse_id, Batch.material_id == material.id, Batch.qty_remaining > 0)
        .order_by(Batch.op_date, Batch.id).with_for_update()).scalars())
    # Учётное в ведомости — все партии, и приход с будущей датой тоже: FIFO без отсечки по дате.
    horizon = max([op_date, *(b.op_date for b in batches)])
    try:
        allocations = allocate_fifo([BatchView(b.id, b.op_date, b.qty_remaining, b.amount_remaining)
                                     for b in batches], qty, horizon)
    except InsufficientStockError:  # учётное за время ведомости не меняется — значит, ошибка программы
        raise OpError("insufficient_stock", f"«{material.name}»: недостача больше остатка", 409) from None
    by_id = {b.id: b for b in batches}
    for allocation in allocations:
        by_id[allocation.batch_id].qty_remaining -= allocation.qty
        by_id[allocation.batch_id].amount_remaining -= allocation.amount
    issue = Issue(doc_type="shortage", op_date=op_date, warehouse_id=inventory.warehouse_id, material_id=material.id,
                  qty=qty, total_cost=total_cost(allocations), reason=f"Инвентаризация №{inventory.id}",
                  photo_media_ids=[], material_name=material.name, unit=material.unit, actor_id=actor.id,
                  actor_name=actor.name)
    db.add(issue)
    db.flush()
    db.add_all(IssueAllocation(issue_id=issue.id, batch_id=a.batch_id, qty=a.qty, amount=a.amount)
               for a in allocations)
    if issue.total_cost > 0:
        add_entry(db, posting_rule(db, "issue", "shortage"), op_date=op_date, amount=issue.total_cost,
                  source_type="issue", source_id=issue.id, material_id=material.id,
                  warehouse_id=inventory.warehouse_id)


def _surplus(db: Session, actor: Actor, inventory: Inventory, material: Material, qty: Decimal, price: Decimal,
             op_date) -> None:
    amount = money(qty * price)
    if amount > MAX_AMOUNT:
        raise OpError("validation", f"{material.name}: сумма излишка слишком большая", extra={"material_id": material.id})
    doc = ReceiptDoc(doc_type="surplus", status="posted", doc_number=f"ИНВ-{inventory.id}", doc_date=op_date,
                     warehouse_id=inventory.warehouse_id, attachment_media_ids=[], actor_id=actor.id,
                     actor_name=actor.name, posted_at=datetime.now(timezone.utc))
    db.add(doc)
    db.flush()
    batch = Batch(receipt_doc_id=doc.id, material_id=material.id, warehouse_id=inventory.warehouse_id,
                  op_date=op_date, qty=qty, qty_remaining=qty, unit_price=unit_price(amount, qty), total_amount=amount,
                  amount_remaining=amount, material_name=material.name, unit=material.unit)
    db.add(batch)
    db.flush()
    if amount > 0:
        add_entry(db, posting_rule(db, "receipt", "surplus"), op_date=op_date, amount=amount,
                  source_type="receipt", source_id=batch.id, material_id=material.id,
                  warehouse_id=inventory.warehouse_id)


def post(db: Session, actor: Actor, inventory_id: int, in_requests: dict[int, Decimal],
         decisions: dict[int, dict]) -> tuple[Inventory, list[dict]]:
    """Провести ведомость: недостачи списать, излишки — по решению, блокировку снять.
    Вторым — материалы, ушедшие недостачей ниже минимума (5.1)."""
    op_date = today()
    lock_period(db, op_date)
    inventory, warehouse = _counting(db, inventory_id)
    lines = _lines(db, inventory.id)
    if any(line.qty_fact is None for line in lines):
        raise OpError("facts_missing", "введите факт по всем строкам ведомости", 409)
    materials = _materials(db, inventory.id)
    result = []
    shortages: dict[int, Decimal] = {}
    for line in lines:
        material = materials[line.material_id]
        line.qty_in_requests = Decimal(str(in_requests.get(line.material_id, 0)))
        # В заявках больше, чем по учёту (взяли со старых запасов) — на полке ожидается 0, не минус.
        diff = (line.qty_fact or Decimal(0)) - max(line.qty_book - line.qty_in_requests, Decimal(0))  # NULL отсечён выше
        if diff:
            result.append({"material_id": material.id, "diff": str(diff)})
        if diff < 0:
            _shortage(db, actor, inventory, material, -diff, op_date)
            shortages[material.id] = -diff
        elif diff > 0:
            decision = decisions.get(line.material_id)
            if not decision:
                raise OpError("surplus_decision_required", f"«{material.name}»: решите, приходовать ли излишек",
                              409, {"material_id": material.id})
            line.surplus_decision = decision["decision"]
            if decision["decision"] == "post":
                try:
                    price = parse_amount(decision.get("price"))
                except ValidationError as exc:
                    raise OpError("validation", f"{material.name}: {exc}", extra={"material_id": material.id}) from None
                line.surplus_price = price
                result[-1]["price"] = str(price)
                _surplus(db, actor, inventory, material, diff, price, op_date)
            result[-1]["decision"] = decision["decision"]
    inventory.status, inventory.closed_by, inventory.closed_at = "posted", actor.id, datetime.now(timezone.utc)
    warehouse.inventory_lock_id = None
    audit(db, actor, "inventory.posted", {"inventory_id": inventory.id, "differences": result})
    db.flush()
    return inventory, low_stock(db, shortages)


def abort(db: Session, actor: Actor, inventory_id: int, reason: str) -> Inventory:
    """Снять зависшую блокировку (Р54): ведомость отменяется, пересчёт заново."""
    inventory, warehouse = _counting(db, inventory_id)
    inventory.status, inventory.abort_reason = "aborted", reason
    inventory.closed_by, inventory.closed_at = actor.id, datetime.now(timezone.utc)
    warehouse.inventory_lock_id = None
    audit(db, actor, "inventory.aborted", {"inventory_id": inventory.id, "reason": reason})
    return inventory


def view(db: Session, inventory: Inventory, with_lines: bool = True) -> dict:
    materials = _materials(db, inventory.id) if with_lines else {}
    return {
        "id": inventory.id, "status": inventory.status, "warehouse_id": inventory.warehouse_id,
        "started_by_name": inventory.started_by_name, "started_at": inventory.started_at,
        "closed_at": inventory.closed_at, "abort_reason": inventory.abort_reason,
        "lines": [{"material_id": line.material_id, "material_name": materials[line.material_id].name,
                   "unit": materials[line.material_id].unit, "is_integer": materials[line.material_id].is_integer,
                   "qty_book": line.qty_book, "qty_in_requests": line.qty_in_requests, "qty_fact": line.qty_fact,
                   "surplus_decision": line.surplus_decision, "surplus_price": line.surplus_price}
                  for line in (_lines(db, inventory.id) if with_lines else [])],
    }


def get(db: Session, inventory_id: int) -> Inventory:
    inventory = db.get(Inventory, inventory_id)
    if inventory is None:
        raise OpError("not_found", "ведомость не найдена", 404)
    return inventory


def list_inventories(db: Session) -> list[Inventory]:
    return list(db.execute(select(Inventory).order_by(Inventory.id.desc()).limit(50)).scalars())
