"""Выгрузка в «PROFK Учёт» (4.3, K9) и реестр приходов для сверки с ЭСФ.

Выгружается только закрытый месяц, целиком: та сторона заменяет период
полностью. Версия растёт, только если месяц переоткрывали и закрыли заново
после прошлой выгрузки; повторная выгрузка без изменений отдаёт ту же версию.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from accounting_service.models import Batch, ExportBatch, LedgerEntry, Material, Period, ReceiptDoc, Supplier
from accounting_service.ops.common import Actor, OpError, audit
from accounting_service.ops.ledger import _check_range

MAX_ROWS = 50_000


def list_exports(db: Session) -> list[ExportBatch]:
    return list(db.scalars(select(ExportBatch).order_by(ExportBatch.month.desc(), ExportBatch.version.desc())))


def _entries(db: Session, start: date, end: date) -> list[dict]:
    rows = db.execute(
        select(LedgerEntry, Material.name, Supplier.name, Supplier.inn)
        .outerjoin(Material, Material.id == LedgerEntry.material_id)
        .outerjoin(Supplier, Supplier.id == LedgerEntry.supplier_id)
        .where(LedgerEntry.op_date >= start, LedgerEntry.op_date < end)
        .order_by(LedgerEntry.op_date, LedgerEntry.id).limit(MAX_ROWS + 1)).all()
    if len(rows) > MAX_ROWS:
        raise OpError("too_many_rows", f"в периоде больше {MAX_ROWS} проводок", 409)
    return [{"id": e.id, "op_date": e.op_date, "debit": e.debit, "credit": e.credit, "amount": e.amount,
             "source_type": e.source_type, "source_id": e.source_id, "reversal_of": e.reversal_of,
             "material": material, "supplier": supplier, "supplier_inn": inn, "request_number": e.request_number,
             "building": e.building_name, "yard": e.yard_name}
            for e, material, supplier, inn in rows]


def receipts(db: Session, date_from: date, date_to: date) -> list[dict]:
    """Приходы от поставщиков за период: поставщик, ИНН, номер, дата, сумма; сторно — с минусом."""
    _check_range(date_from, date_to)
    total = func.coalesce(func.sum(Batch.total_amount), 0)
    # inner join: приход без строк не проводится (схема прихода требует строки); сторно берёт партии исходного
    rows = db.execute(
        select(ReceiptDoc, Supplier.name, Supplier.inn, total)
        .outerjoin(Supplier, Supplier.id == ReceiptDoc.supplier_id)
        .join(Batch, Batch.receipt_doc_id == func.coalesce(ReceiptDoc.reversal_of_doc_id, ReceiptDoc.id))
        .where(ReceiptDoc.doc_type == "purchase", ReceiptDoc.status == "posted",
               ReceiptDoc.doc_date >= date_from, ReceiptDoc.doc_date <= date_to)
        .group_by(ReceiptDoc.id, Supplier.name, Supplier.inn)
        .order_by(ReceiptDoc.doc_date, ReceiptDoc.id).limit(MAX_ROWS + 1)).all()
    if len(rows) > MAX_ROWS:  # обрезанный реестр выглядел бы полным — для сверки хуже отказа
        raise OpError("too_many_rows", f"в периоде больше {MAX_ROWS} приходов", 409)
    return [{"doc_id": d.id, "doc_date": d.doc_date, "doc_number": d.doc_number, "supplier": name, "supplier_inn": inn,
             "amount": -amount if d.reversal_of_doc_id else amount, "reversal_of_doc_id": d.reversal_of_doc_id}
            for d, name, inn, amount in rows]


def export(db: Session, actor: Actor, month: date) -> dict:
    start = month.replace(day=1)
    period = db.execute(select(Period).where(Period.month == start).with_for_update()).scalar_one_or_none()
    if period is None or period.closed_at is None:
        raise OpError("period_not_closed", f"выгружается только закрытый месяц, {start:%m.%Y} открыт", 409)
    last = db.scalars(select(ExportBatch).where(ExportBatch.month == start)
                      .order_by(ExportBatch.version.desc()).limit(1)).first()
    if last is None or last.created_at < period.closed_at:  # первая или месяц закрыт заново после выгрузки
        last = ExportBatch(month=start, version=(last.version + 1) if last else 1, created_by=actor.name[:64],
                           created_at=datetime.now(timezone.utc))  # те же часы, что у closed_at
        db.add(last)
        db.flush()
        audit(db, actor, "export.created", {"month": start.isoformat(), "version": last.version})
    following = (start + timedelta(days=32)).replace(day=1)
    return {"month": start, "version": last.version, "created_at": last.created_at, "created_by": last.created_by,
            "closed_at": period.closed_at, "entries": _entries(db, start, following),
            "receipts": receipts(db, start, following - timedelta(days=1))}
