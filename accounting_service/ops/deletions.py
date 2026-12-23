"""Удаление ошибочных записей суперадмином (решение владельца 2026-12-12).

Учёт по-прежнему исправляется сторно; удаление — для ошибок ввода, которые не
должны оставлять следа в регистрах. Поэтому оно строже сторно:

* документ — только в открытом месяце (`lock_period`) и «нетронутым»: выдача,
  которую не сторнировали и которая сама не сторно; приход, из партий которого
  ничего не выдавалось (даже сторнированная выдача держит распределение);
* удаление обратно проведению: остатки партий, проводки и закупка возвращаются,
  в журнал пишется снимок удалённого;
* справочник с движениями не удаляется, а скрывается (`is_active = false`) —
  иначе порвутся ссылки истории; категорию с материалами удалить нельзя.

Запись идемпотентности проведения (`issue_postings`) не удаляется: это журнал,
а повтор того же ключа и раньше возвращал сохранённый результат.
"""
from sqlalchemy import delete, exists, select
from sqlalchemy.orm import Session

from accounting_service.models import (
    Batch, Issue, IssueAllocation, InventoryLine, LedgerEntry, Material, MaterialCategory, Purchase,
    PurchaseLine, ReceiptDoc, Supplier,
)
from accounting_service.ops import purchases
from accounting_service.ops.common import Actor, OpError, audit, lock_period, lock_warehouse


def _reason(reason: str) -> str:
    reason = (reason or "").strip()
    if not reason:
        raise OpError("reason_required", "укажите причину удаления")
    return reason


def _drop_ledger(db: Session, source_type: str, source_ids: list[int]) -> None:
    if source_ids:
        db.execute(delete(LedgerEntry).where(LedgerEntry.source_type == source_type,
                                             LedgerEntry.source_id.in_(source_ids)))


def _still_exists(db: Session, model, row_id: int, message: str) -> None:
    """После блокировки партий: параллельное такое же удаление уже вернуло остаток (A15-20).
    `FOR UPDATE` на самом документе нельзя — у рантайм-роли нет UPDATE на `issues`."""
    if not db.scalar(select(exists().where(model.id == row_id))):
        raise OpError("not_found", message, 404)


#: Документы, которые можно удалить. Излишек/недостача — последствия проведённой
#: инвентаризации: их правят инвентаризацией, удаление рассогласовало бы ведомость.
DELETABLE_ISSUES = ("request", "object", "waste")
DELETABLE_RECEIPTS = ("purchase",)


def _inventory_document() -> OpError:
    return OpError("inventory_document", "документ инвентаризации удалить нельзя — исправьте инвентаризацией", 409)


def delete_issue(db: Session, actor: Actor, issue_id: int, reason: str) -> None:
    """Удалить выдачу: количество и сумма возвращаются в партии, проводка исчезает."""
    reason = _reason(reason)
    issue = db.get(Issue, issue_id)
    if issue is None:
        raise OpError("not_found", "списание не найдено", 404)
    if issue.doc_type not in DELETABLE_ISSUES:
        raise _inventory_document()
    lock_period(db, issue.op_date)
    lock_warehouse(db, issue.warehouse_id)
    reversed_ = db.scalar(select(exists().where(Issue.reversal_of_issue_id == issue_id)))
    if issue.reversal_of_issue_id is not None or reversed_:
        raise OpError("issue_reversed", "сторнированное списание и само сторно не удаляются", 409)
    allocations = list(db.execute(select(IssueAllocation).where(IssueAllocation.issue_id == issue_id)).scalars())
    batches = {b.id: b for b in db.execute(
        select(Batch).where(Batch.id.in_(sorted(a.batch_id for a in allocations)))
        .order_by(Batch.material_id, Batch.op_date, Batch.id).with_for_update()).scalars()}
    _still_exists(db, Issue, issue_id, "списание не найдено")
    for allocation in allocations:
        batches[allocation.batch_id].qty_remaining += allocation.qty
        batches[allocation.batch_id].amount_remaining += allocation.amount
    snapshot = {"issue_id": issue.id, "doc_type": issue.doc_type, "op_date": issue.op_date.isoformat(),
                "material": issue.material_name, "qty": str(issue.qty), "total_cost": str(issue.total_cost),
                "request_number": issue.request_number, "reason": reason}
    _drop_ledger(db, "issue", [issue.id])
    db.execute(delete(IssueAllocation).where(IssueAllocation.issue_id == issue_id))
    db.delete(issue)
    audit(db, actor, "issue.deleted", snapshot)
    db.flush()


def delete_receipt(db: Session, actor: Actor, doc_id: int, reason: str) -> None:
    """Удалить приход целиком: партии и проводки; закупка снова ждёт поставки."""
    reason = _reason(reason)
    doc = db.get(ReceiptDoc, doc_id)
    if doc is None:
        raise OpError("not_found", "приход не найден", 404)
    if doc.doc_type not in DELETABLE_RECEIPTS:
        raise _inventory_document()
    lock_period(db, doc.doc_date)
    lock_warehouse(db, doc.warehouse_id)
    reversed_ = db.scalar(select(exists().where(ReceiptDoc.reversal_of_doc_id == doc_id)))
    if doc.reversal_of_doc_id is not None or reversed_:
        raise OpError("receipt_reversed", "сторнированный приход и само сторно не удаляются", 409)
    batches = list(db.execute(select(Batch).where(Batch.receipt_doc_id == doc_id)
                              .order_by(Batch.material_id, Batch.op_date, Batch.id).with_for_update()).scalars())
    _still_exists(db, ReceiptDoc, doc_id, "приход не найден")
    batch_ids = [b.id for b in batches]
    touched = batch_ids and db.scalar(select(exists().where(IssueAllocation.batch_id.in_(batch_ids))))
    if touched or any(b.qty_remaining != b.qty for b in batches):
        raise OpError("receipt_consumed", "из прихода уже выдавали — сначала удалите выдачи", 409)
    if doc.purchase_id:
        purchases.unreceive(db, doc.purchase_id, [(b.material_id, b.qty / db.get_one(Material, b.material_id)
                                                   .purchase_factor) for b in batches])
    snapshot = {"doc_id": doc.id, "doc_date": doc.doc_date.isoformat(), "doc_number": doc.doc_number,
                "supplier_id": doc.supplier_id, "purchase_id": doc.purchase_id, "reason": reason,
                "lines": [{"material": b.material_name, "qty": str(b.qty), "amount": str(b.total_amount)}
                          for b in batches]}
    _drop_ledger(db, "receipt", batch_ids)
    db.execute(delete(Batch).where(Batch.receipt_doc_id == doc_id))
    db.delete(doc)
    audit(db, actor, "receipt.deleted", snapshot)
    db.flush()


def _used(db: Session, *conditions) -> bool:
    return any(db.scalar(select(exists().where(c))) for c in conditions)


def delete_material(db: Session, actor: Actor, row_id: int) -> str:
    """Без движений — удалить; с движениями — скрыть из выбора."""
    material = db.get(Material, row_id)
    if material is None:
        raise OpError("not_found", "запись не найдена", 404)
    if _used(db, Batch.material_id == row_id, Issue.material_id == row_id, PurchaseLine.material_id == row_id,
             InventoryLine.material_id == row_id, LedgerEntry.material_id == row_id):
        material.is_active = False
        result = "hidden"
    else:
        db.delete(material)
        result = "deleted"
    audit(db, actor, f"material.{result}", {"id": row_id, "name": material.name})
    db.flush()
    return result


def delete_supplier(db: Session, actor: Actor, row_id: int) -> str:
    supplier = db.get(Supplier, row_id)
    if supplier is None:
        raise OpError("not_found", "запись не найдена", 404)
    if _used(db, ReceiptDoc.supplier_id == row_id, Purchase.supplier_id == row_id,
             LedgerEntry.supplier_id == row_id):
        supplier.is_active = False
        result = "hidden"
    else:
        db.delete(supplier)
        result = "deleted"
    audit(db, actor, f"supplier.{result}", {"id": row_id, "name": supplier.name})
    db.flush()
    return result


def delete_category(db: Session, actor: Actor, row_id: int) -> str:
    category = db.get(MaterialCategory, row_id)
    if category is None:
        raise OpError("not_found", "запись не найдена", 404)
    if _used(db, Material.category_id == row_id):
        raise OpError("category_in_use", "в категории есть материалы — сначала перенесите или удалите их", 409)
    db.delete(category)
    audit(db, actor, "category.deleted", {"id": row_id, "name": category.name})
    db.flush()
    return "deleted"
