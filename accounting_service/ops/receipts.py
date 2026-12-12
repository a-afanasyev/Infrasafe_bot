"""Приход документом (design, раздел 4): вложение обязательно (Р19).

Строки вводятся в единицах закупки с суммой за строку; партия хранит
`qty = qty_закупки × factor` и сумму как введено (L1). Сторно — только
нетронутого прихода: ни одна партия не начата.
"""
from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from accounting_service.core.fifo import ValidationError, parse_amount, parse_qty, to_stock_qty, unit_price
from accounting_service.models import Batch, Issue, IssueAllocation, LedgerEntry, Material, ReceiptDoc, Supplier
from accounting_service.ops import purchases
from accounting_service.ops.common import (
    Actor, OpError, add_entry, audit, check_op_date, is_period_open, lock_period, lock_warehouse, low_stock,
    posting_rule, today,
)

MAX_LINES = 200


def _lines(db: Session, lines: list[dict]) -> list[tuple[Material, Decimal, Decimal]]:
    if not lines or len(lines) > MAX_LINES:
        raise OpError("validation", f"в документе от 1 до {MAX_LINES} строк")
    result = []
    for line in lines:
        material = db.get(Material, line["material_id"])
        if material is None or not material.is_active:
            raise OpError("material_not_found", "материал не найден или выключен", 404,
                          {"material_id": line["material_id"]})
        try:
            qty = to_stock_qty(parse_qty(line["qty"]), material.purchase_factor, is_integer=material.is_integer)
            amount = parse_amount(line["amount"])
        except ValidationError as exc:
            raise OpError("validation", f"{material.name}: {exc}", extra={"material_id": material.id}) from None
        result.append((material, qty, amount))
    return result


def post_receipt(db: Session, actor: Actor, data: dict) -> ReceiptDoc:
    """Провести приход сразу: шапка, партии, проводки 1010/6010."""
    if not data.get("attachment_media_ids"):
        raise OpError("attachment_required", "приложите накладную или фото документа")
    op_date: date = data["doc_date"]
    check_op_date(op_date)
    lock_period(db, op_date)
    warehouse = lock_warehouse(db, data.get("warehouse_id"))
    supplier = db.get(Supplier, data["supplier_id"]) if data.get("supplier_id") else None
    if data.get("supplier_id") and supplier is None:
        raise OpError("supplier_not_found", "поставщик не найден", 404)
    lines = _lines(db, data["lines"])
    if data.get("purchase_id"):
        purchases.receive(db, data["purchase_id"], [(material.id, qty / material.purchase_factor)
                                                    for material, qty, _ in lines])
    rule = posting_rule(db, "receipt", "purchase")
    doc = ReceiptDoc(doc_type="purchase", status="posted", supplier_id=data.get("supplier_id"),
                     purchase_id=data.get("purchase_id"),
                     doc_number=data.get("doc_number"), doc_date=op_date, warehouse_id=warehouse.id,
                     attachment_media_ids=list(data["attachment_media_ids"]), actor_id=actor.id,
                     actor_name=actor.name, posted_at=datetime.now(timezone.utc))
    db.add(doc)
    db.flush()
    for material, qty, amount in lines:
        batch = Batch(receipt_doc_id=doc.id, material_id=material.id, warehouse_id=warehouse.id, op_date=op_date,
                      qty=qty, qty_remaining=qty, unit_price=unit_price(amount, qty), total_amount=amount,
                      amount_remaining=amount, material_name=material.name, unit=material.unit)
        db.add(batch)
        db.flush()
        if amount > 0:
            add_entry(db, rule, op_date=op_date, amount=amount, source_type="receipt", source_id=batch.id,
                      material_id=material.id, warehouse_id=warehouse.id, supplier_id=doc.supplier_id)
    audit(db, actor, "receipt.posted", {"doc_id": doc.id, "lines": len(lines)})
    return doc


def redate_receipt(db: Session, actor: Actor, doc_id: int, new_date: date, reason: str) -> ReceiptDoc:
    """Перенести приход на другую дату (решение владельца 2026-12-12): документ, его партии и
    проводки — одной датой. Оба месяца открыты; не в будущем и не раньше запуска; если из
    прихода уже выдавали — не позже первой такой выдачи (иначе выдали бы раньше, чем пришло)."""
    reason = (reason or "").strip()
    if not reason:
        raise OpError("reason_required", "укажите причину переноса даты")
    doc = db.get(ReceiptDoc, doc_id)
    if doc is None:
        raise OpError("not_found", "приход не найден", 404)
    if doc.doc_type != "purchase":
        raise OpError("inventory_document", "документ инвентаризации переносить нельзя — исправьте инвентаризацией", 409)
    old_date = doc.doc_date
    if new_date == old_date:
        return doc
    check_op_date(new_date)
    for day in sorted({old_date, new_date}):  # порядок блокировок: месяцы по возрастанию
        lock_period(db, day)
    lock_warehouse(db, doc.warehouse_id)
    reversed_ = db.execute(select(ReceiptDoc.id).where(ReceiptDoc.reversal_of_doc_id == doc_id)).first()
    if doc.reversal_of_doc_id is not None or reversed_:
        raise OpError("receipt_reversed", "сторнированный приход и само сторно не переносятся", 409)
    batches = list(db.execute(select(Batch).where(Batch.receipt_doc_id == doc_id)
                              .order_by(Batch.material_id, Batch.op_date, Batch.id).with_for_update()).scalars())
    batch_ids = [b.id for b in batches]
    first_issue = batch_ids and db.scalar(select(func.min(Issue.op_date)).join(
        IssueAllocation, IssueAllocation.issue_id == Issue.id).where(IssueAllocation.batch_id.in_(batch_ids)))
    if first_issue and new_date > first_issue:
        raise OpError("receipt_used_earlier", f"из прихода выдавали {first_issue:%d.%m.%Y} — "
                      "переносить можно не позже этой даты", 409, {"first_issue": first_issue.isoformat()})
    doc.doc_date = new_date
    for batch in batches:
        batch.op_date = new_date
    if batch_ids:
        db.execute(update(LedgerEntry).where(LedgerEntry.source_type == "receipt", LedgerEntry.source_id.in_(batch_ids))
                   .values(op_date=new_date))
    audit(db, actor, "receipt.redated", {"doc_id": doc.id, "from": old_date.isoformat(), "to": new_date.isoformat(),
                                         "reason": reason})
    db.flush()
    return doc


def reverse_receipt(db: Session, actor: Actor, doc_id: int, reason: str) -> tuple[ReceiptDoc, list[dict]]:
    """Сторно нетронутого прихода датой исходного, если месяц открыт, иначе сегодня."""
    if not (reason or "").strip():
        raise OpError("reason_required", "укажите причину сторно")
    doc = db.get(ReceiptDoc, doc_id)
    if doc is None or doc.reversal_of_doc_id is not None:
        raise OpError("not_found", "приход не найден", 404)

    def reversed_already() -> bool:
        return db.execute(select(ReceiptDoc.id).where(ReceiptDoc.reversal_of_doc_id == doc_id)).first() is not None

    if reversed_already():
        raise OpError("already_reversed", "приход уже сторнирован", 409)
    op_date = doc.doc_date if is_period_open(db, doc.doc_date) else today()
    lock_period(db, op_date)
    lock_warehouse(db, doc.warehouse_id)
    batches = list(db.execute(select(Batch).where(Batch.receipt_doc_id == doc_id)
                              .order_by(Batch.material_id, Batch.op_date, Batch.id).with_for_update()).scalars())
    if reversed_already():  # параллельное сторно успело, пока ждали блокировку партий
        raise OpError("already_reversed", "приход уже сторнирован", 409)
    if any(b.qty_remaining != b.qty for b in batches):
        raise OpError("receipt_consumed", "из прихода уже списано — сначала сторнируйте расходы", 409)
    if doc.purchase_id:
        purchases.unreceive(db, doc.purchase_id, [(b.material_id, b.qty / db.get_one(Material, b.material_id)
                                                   .purchase_factor) for b in batches])
    reversal = ReceiptDoc(doc_type=doc.doc_type, status="posted", supplier_id=doc.supplier_id,
                          doc_number=doc.doc_number, doc_date=op_date, warehouse_id=doc.warehouse_id,
                          attachment_media_ids=[], reversal_of_doc_id=doc.id, actor_id=actor.id,
                          actor_name=actor.name, posted_at=datetime.now(timezone.utc))
    db.add(reversal)
    db.flush()
    rule = posting_rule(db, "receipt", "purchase")
    for batch in batches:
        batch.qty_remaining = Decimal(0)
        batch.amount_remaining = Decimal(0)
        original = db.execute(select(LedgerEntry).where(
            LedgerEntry.source_type == "receipt", LedgerEntry.source_id == batch.id,
            LedgerEntry.reversal_of.is_(None)).with_for_update()).scalar_one_or_none()  # против пересборки
        if original is not None:
            add_entry(db, rule, op_date=op_date, amount=original.amount, source_type="receipt_reversal",
                      source_id=reversal.id, reversal_of=original, material_id=batch.material_id,
                      warehouse_id=batch.warehouse_id, supplier_id=doc.supplier_id)
    audit(db, actor, "receipt.reversed", {"doc_id": doc.id, "reversal_id": reversal.id, "reason": reason})
    db.flush()
    gone: dict[int, Decimal] = {}
    for batch in batches:
        gone[batch.material_id] = gone.get(batch.material_id, Decimal(0)) + batch.qty
    return reversal, low_stock(db, gone)
