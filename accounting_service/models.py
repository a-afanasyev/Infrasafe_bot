"""Схема БД `uk_accounting` (design 3.2). Операции появляются с этапа 2.

Инварианты v1 сохраняются: операции append-only, сторно ссылкой, запрет
отрицательных остатков — CHECK, снапшоты имён, деньги и количества — Decimal.
"""
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import (
    JSON, Boolean, CheckConstraint, Date, DateTime, ForeignKey, Index, Integer,
    Numeric, String, Text, UniqueConstraint, Uuid, text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

QTY = Numeric(12, 3)
MONEY = Numeric(14, 2)
PRICE = Numeric(14, 4)  # справочная цена за учётную единицу


def now() -> datetime:
    return datetime.now(timezone.utc)


def _created() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), default=now, server_default=text("CURRENT_TIMESTAMP"))


def _flag(default: bool) -> Mapped[bool]:
    return mapped_column(Boolean, default=default, server_default=text("true" if default else "false"))


class Base(DeclarativeBase):
    pass


class Warehouse(Base):
    __tablename__ = "warehouses"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200), unique=True)
    is_active: Mapped[bool] = _flag(True)
    # NULL = склад открыт; id идущей инвентаризации = заблокирован (design, развилка 3).
    inventory_lock_id: Mapped[int | None] = mapped_column(Integer, nullable=True)


class MaterialCategory(Base):
    __tablename__ = "material_categories"
    __table_args__ = (UniqueConstraint("prefix", name="uq_material_categories_prefix"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200), unique=True)
    account_code: Mapped[str] = mapped_column(String(10), default="1010", server_default="1010")
    # Артикул позиции = «<префикс>-<номер>», префикс латиницей по-узбекски (решение владельца 2026-12-12);
    # без префикса — «K<id>».
    prefix: Mapped[str | None] = mapped_column(String(10), nullable=True)
    sku_seq: Mapped[int] = mapped_column(Integer, default=0, server_default="0")  # последний выданный номер


class Material(Base):
    __tablename__ = "materials"
    __table_args__ = (CheckConstraint("purchase_factor > 0", name="ck_materials_factor_positive"),
                      UniqueConstraint("sku", name="uq_materials_sku"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(300), unique=True)
    name_uz: Mapped[str | None] = mapped_column(String(300), nullable=True)
    sku: Mapped[str | None] = mapped_column(String(100), nullable=True)  # артикул; выдаётся при создании
    category_id: Mapped[int] = mapped_column(ForeignKey("material_categories.id", ondelete="RESTRICT"), index=True)
    unit: Mapped[str] = mapped_column(String(30))  # учётная
    purchase_unit: Mapped[str] = mapped_column(String(30))
    # учётных единиц в одной единице закупки (L1)
    purchase_factor: Mapped[Decimal] = mapped_column(QTY, default=Decimal("1"), server_default="1")
    is_integer: Mapped[bool] = _flag(False)  # штучный (L2)
    min_stock: Mapped[Decimal | None] = mapped_column(QTY, nullable=True)
    is_active: Mapped[bool] = _flag(True)
    # Фото «как выглядит на складе» — id файла в media-service; ставит только прокси после загрузки.
    photo_media_id: Mapped[int | None] = mapped_column(Integer, nullable=True)


class Unit(Base):
    """Справочник единиц измерения. Позиция хранит название единицы строкой (снимки в
    документах — тоже строки), поэтому переименование единицы переписывает позиции."""
    __tablename__ = "units"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(30), unique=True)
    name_uz: Mapped[str | None] = mapped_column(String(30), nullable=True)
    is_active: Mapped[bool] = _flag(True)


class Supplier(Base):
    __tablename__ = "suppliers"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(300))
    inn: Mapped[str | None] = mapped_column(String(20), nullable=True)
    contacts: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = _flag(True)


class Purchase(Base):
    __tablename__ = "purchases"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    status: Mapped[str] = mapped_column(String(20), default="draft")  # draft/pending_approval/approved/closed
    supplier_id: Mapped[int | None] = mapped_column(ForeignKey("suppliers.id", ondelete="RESTRICT"), nullable=True)
    total_amount: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"), server_default="0")
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    actor_id: Mapped[str] = mapped_column(String(64))
    actor_name: Mapped[str] = mapped_column(String(200))
    approved_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = _created()


class PurchaseLine(Base):
    __tablename__ = "purchase_lines"
    __table_args__ = (CheckConstraint("qty > 0 AND qty_received >= 0", name="ck_purchase_lines_qty"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    purchase_id: Mapped[int] = mapped_column(ForeignKey("purchases.id", ondelete="RESTRICT"), index=True)
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id", ondelete="RESTRICT"))
    qty: Mapped[Decimal] = mapped_column(QTY)
    qty_received: Mapped[Decimal] = mapped_column(QTY, default=Decimal("0"), server_default="0")
    price: Mapped[Decimal | None] = mapped_column(PRICE, nullable=True)
    source_kind: Mapped[str] = mapped_column(String(20))  # request/deficit/stock_up
    source_ref: Mapped[str | None] = mapped_column(String(64), nullable=True)  # номер заявки


class ReceiptDoc(Base):
    __tablename__ = "receipt_docs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    doc_type: Mapped[str] = mapped_column(String(20))  # purchase/surplus
    status: Mapped[str] = mapped_column(String(20), default="draft")  # draft/posted
    supplier_id: Mapped[int | None] = mapped_column(ForeignKey("suppliers.id", ondelete="RESTRICT"), nullable=True)
    doc_number: Mapped[str | None] = mapped_column(String(100), nullable=True)
    doc_date: Mapped[date] = mapped_column(Date)
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouses.id", ondelete="RESTRICT"))
    purchase_id: Mapped[int | None] = mapped_column(ForeignKey("purchases.id", ondelete="RESTRICT"), nullable=True)
    attachment_media_ids: Mapped[list] = mapped_column(JSON, default=list)
    reversal_of_doc_id: Mapped[int | None] = mapped_column(
        ForeignKey("receipt_docs.id", ondelete="RESTRICT"), nullable=True, unique=True)
    actor_id: Mapped[str] = mapped_column(String(64))
    actor_name: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = _created()
    posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Batch(Base):
    """FIFO-партия = строка прихода. Порядок расхода — `op_date, id` (развилка 2)."""
    __tablename__ = "batches"
    __table_args__ = (
        CheckConstraint("qty > 0", name="ck_batches_qty_positive"),
        CheckConstraint("qty_remaining >= 0 AND qty_remaining <= qty", name="ck_batches_remaining_range"),
        CheckConstraint("amount_remaining >= 0 AND amount_remaining <= total_amount",
                        name="ck_batches_amount_remaining_range"),
        # Израсходованная партия не держит копеек: иначе сальдо 1010 (K5) уплывёт.
        CheckConstraint("qty_remaining > 0 OR amount_remaining = 0", name="ck_batches_empty_has_no_amount"),
        CheckConstraint("unit_price >= 0", name="ck_batches_unit_price_nonnegative"),
        Index("ix_batches_fifo", "warehouse_id", "material_id", "op_date", "id"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    receipt_doc_id: Mapped[int] = mapped_column(ForeignKey("receipt_docs.id", ondelete="RESTRICT"), index=True)
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id", ondelete="RESTRICT"))
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouses.id", ondelete="RESTRICT"))
    op_date: Mapped[date] = mapped_column(Date)
    qty: Mapped[Decimal] = mapped_column(QTY)
    qty_remaining: Mapped[Decimal] = mapped_column(QTY)
    unit_price: Mapped[Decimal] = mapped_column(PRICE)  # справочно; себестоимость — от total_amount
    total_amount: Mapped[Decimal] = mapped_column(MONEY)
    # Несписанная часть суммы партии: себестоимость расхода берётся из неё
    # (core/fifo.py). Сальдо 1010 (K5) = SUM(amount_remaining).
    amount_remaining: Mapped[Decimal] = mapped_column(MONEY)
    material_name: Mapped[str] = mapped_column(String(300))
    unit: Mapped[str] = mapped_column(String(30))


class Issue(Base):
    """Расход. Append-only: исправление — только сторно (`reversal_of_issue_id`)."""
    __tablename__ = "issues"
    __table_args__ = (
        CheckConstraint("qty > 0", name="ck_issues_qty_positive"),
        CheckConstraint("total_cost >= 0", name="ck_issues_total_cost_nonnegative"),
        Index("ix_issues_request_number", "request_number"),
        Index("ix_issues_posting_id", "posting_id"),
        Index("ix_issues_op_date", "op_date"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    doc_type: Mapped[str] = mapped_column(String(20))  # request/object/waste/shortage
    op_date: Mapped[date] = mapped_column(Date)
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouses.id", ondelete="RESTRICT"))
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id", ondelete="RESTRICT"))
    qty: Mapped[Decimal] = mapped_column(QTY)
    total_cost: Mapped[Decimal] = mapped_column(MONEY)
    posting_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    source_line_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True, unique=True)
    # снапшоты заявки и объекта: сервис ядро не вызывает
    request_number: Mapped[str | None] = mapped_column(String(20), nullable=True)
    yard_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    building_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    apartment: Mapped[str | None] = mapped_column(String(50), nullable=True)
    executor_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    executor_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    object_kind: Mapped[str | None] = mapped_column(String(20), nullable=True)  # building/yard/general
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    cost_bearer: Mapped[str] = mapped_column(String(30), default="uk", server_default="uk")
    no_photo_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    photo_media_ids: Mapped[list] = mapped_column(JSON, default=list)
    reversal_of_issue_id: Mapped[int | None] = mapped_column(
        ForeignKey("issues.id", ondelete="RESTRICT"), nullable=True, unique=True)
    material_name: Mapped[str] = mapped_column(String(300))
    unit: Mapped[str] = mapped_column(String(30))
    actor_id: Mapped[str] = mapped_column(String(64))
    actor_name: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = _created()


class IssueAllocation(Base):
    """Расход ↔ партия. `batches.qty_remaining = qty − SUM(allocations.qty)`."""
    __tablename__ = "issue_allocations"
    __table_args__ = (CheckConstraint("qty > 0 AND amount >= 0", name="ck_issue_allocations_positive"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    issue_id: Mapped[int] = mapped_column(ForeignKey("issues.id", ondelete="RESTRICT"), index=True)
    batch_id: Mapped[int] = mapped_column(ForeignKey("batches.id", ondelete="RESTRICT"), index=True)
    qty: Mapped[Decimal] = mapped_column(QTY)
    amount: Mapped[Decimal] = mapped_column(MONEY)


class IssuePosting(Base):
    """Идемпотентность проведения (design 2.1): ключ, хэш содержимого, результат."""
    __tablename__ = "issue_postings"
    posting_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    content_hash: Mapped[str] = mapped_column(String(64))
    result: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = _created()


class Inventory(Base):
    __tablename__ = "inventories"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouses.id", ondelete="RESTRICT"), index=True)
    status: Mapped[str] = mapped_column(String(20), default="counting")  # counting/posted/aborted
    started_by: Mapped[str] = mapped_column(String(64))
    started_by_name: Mapped[str] = mapped_column(String(200))
    started_at: Mapped[datetime] = _created()
    closed_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    abort_reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class InventoryLine(Base):
    __tablename__ = "inventory_lines"
    __table_args__ = (UniqueConstraint("inventory_id", "material_id", name="uq_inventory_lines_material"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    inventory_id: Mapped[int] = mapped_column(ForeignKey("inventories.id", ondelete="RESTRICT"))
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id", ondelete="RESTRICT"))
    qty_book: Mapped[Decimal] = mapped_column(QTY)
    qty_in_requests: Mapped[Decimal | None] = mapped_column(QTY, nullable=True)  # И14, приходит из ядра
    qty_fact: Mapped[Decimal | None] = mapped_column(QTY, nullable=True)
    surplus_decision: Mapped[str | None] = mapped_column(String(10), nullable=True)  # post/ignore (И12)
    surplus_price: Mapped[Decimal | None] = mapped_column(PRICE, nullable=True)


class PostingRule(Base):
    """«Тип операции × назначение → Дт / Кт»; правит бухгалтер."""
    __tablename__ = "posting_rules"
    __table_args__ = (UniqueConstraint("op_type", "purpose", name="uq_posting_rules_op_purpose"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    op_type: Mapped[str] = mapped_column(String(30))
    purpose: Mapped[str] = mapped_column(String(30), default="", server_default="")
    debit: Mapped[str] = mapped_column(String(10))
    credit: Mapped[str] = mapped_column(String(10))


class LedgerEntry(Base):
    """Проводка — производная от операции; в открытом периоде пересобирается."""
    __tablename__ = "ledger_entries"
    __table_args__ = (
        # Сторно — проводка с переставленными счетами, сумма всегда неотрицательна.
        CheckConstraint("amount >= 0", name="ck_ledger_entries_amount_nonnegative"),
        Index("ix_ledger_entries_op_date", "op_date"),
        Index("ix_ledger_entries_source", "source_type", "source_id"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    op_date: Mapped[date] = mapped_column(Date)
    debit: Mapped[str] = mapped_column(String(10))
    credit: Mapped[str] = mapped_column(String(10))
    amount: Mapped[Decimal] = mapped_column(MONEY)
    source_type: Mapped[str] = mapped_column(String(20))  # receipt/issue
    source_id: Mapped[int] = mapped_column(Integer)
    material_id: Mapped[int | None] = mapped_column(ForeignKey("materials.id", ondelete="RESTRICT"), nullable=True)
    warehouse_id: Mapped[int | None] = mapped_column(ForeignKey("warehouses.id", ondelete="RESTRICT"), nullable=True)
    supplier_id: Mapped[int | None] = mapped_column(ForeignKey("suppliers.id", ondelete="RESTRICT"), nullable=True)
    request_number: Mapped[str | None] = mapped_column(String(20), nullable=True)
    yard_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    building_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    reversal_of: Mapped[int | None] = mapped_column(ForeignKey("ledger_entries.id", ondelete="RESTRICT"), nullable=True)
    created_at: Mapped[datetime] = _created()


class Period(Base):
    __tablename__ = "periods"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    month: Mapped[date] = mapped_column(Date, unique=True)  # первое число месяца
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    closed_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reopen_log: Mapped[list] = mapped_column(JSON, default=list)  # [{at, by, reason}]


class ExportBatch(Base):
    __tablename__ = "export_batches"
    __table_args__ = (UniqueConstraint("month", "version", name="uq_export_batches_month_version"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    month: Mapped[date] = mapped_column(Date)
    version: Mapped[int] = mapped_column(Integer)
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = _created()


class AuditLog(Base):
    """Все команды с автором (H3)."""
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    action: Mapped[str] = mapped_column(String(50), index=True)
    actor_id: Mapped[str] = mapped_column(String(64))
    actor_name: Mapped[str] = mapped_column(String(200))
    payload: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = _created()
