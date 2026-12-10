"""Данные печатных форм (4.4): приходный ордер и списания за период.

Опись и сличительная ведомость берут ведомость инвентаризации, акт по заявке — списания заявки.
"""
from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from accounting_service.models import Batch, Issue, Material, ReceiptDoc, Supplier, Warehouse
from accounting_service.ops.common import OpError
from accounting_service.ops.ledger import _check_range

MAX_ISSUES = 5_000


def receipt(db: Session, doc_id: int) -> dict:
    row = db.execute(select(ReceiptDoc, Supplier.name, Supplier.inn)
                     .outerjoin(Supplier, Supplier.id == ReceiptDoc.supplier_id)
                     .where(ReceiptDoc.id == doc_id)).first()
    if row is None:
        raise OpError("receipt_not_found", "прихода с этим номером нет", 404)
    doc, supplier, inn = row
    sign = -1 if doc.reversal_of_doc_id else 1  # сторно — с минусом, как в реестре приходов
    # сторно печатается строками исходного прихода (партии у них общие)
    lines = db.execute(select(Batch, Material.name, Material.unit, Warehouse.name)
                       .join(Material, Material.id == Batch.material_id)
                       .join(Warehouse, Warehouse.id == Batch.warehouse_id)
                       .where(Batch.receipt_doc_id == func.coalesce(doc.reversal_of_doc_id, doc.id))
                       .order_by(Batch.id)).all()
    return {"id": doc.id, "doc_type": doc.doc_type, "doc_date": doc.doc_date, "doc_number": doc.doc_number,
            "supplier": supplier, "supplier_inn": inn, "reversal_of_doc_id": doc.reversal_of_doc_id,
            "warehouse": lines[0][3] if lines else None,
            "lines": [{"material": name, "unit": unit, "qty": sign * b.qty, "amount": sign * b.total_amount}
                      for b, name, unit, _ in lines]}


def issues(db: Session, date_from: date, date_to: date, doc_types: Sequence[str] | None) -> list[Issue]:
    _check_range(date_from, date_to)
    query = select(Issue).where(Issue.op_date >= date_from, Issue.op_date <= date_to)
    if doc_types:
        query = query.where(Issue.doc_type.in_(doc_types))
    rows = list(db.execute(query.order_by(Issue.op_date, Issue.id).limit(MAX_ISSUES + 1)).scalars())
    if len(rows) > MAX_ISSUES:
        raise OpError("too_many_rows", f"в периоде больше {MAX_ISSUES} списаний — сократите период", 409)
    return rows
