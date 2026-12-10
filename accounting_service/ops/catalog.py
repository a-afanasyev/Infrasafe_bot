"""Справочники: категории, материалы с двумя единицами (L1), поставщики, склады."""
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from accounting_service.core.fifo import ValidationError, parse_qty
from accounting_service.models import MONEY, QTY, Batch, Material, MaterialCategory, Supplier
from accounting_service.ops.common import Actor, OpError, audit

CATEGORY_FIELDS = ("name", "account_code")
MATERIAL_FIELDS = ("name", "name_uz", "sku", "category_id", "unit", "purchase_unit", "purchase_factor",
                   "is_integer", "min_stock", "is_active")
SUPPLIER_FIELDS = ("name", "inn", "contacts", "is_active")
#: Пока по материалу есть движения, учётная единица и коэффициент не меняются:
#: иначе старые партии и новые количества окажутся в разных единицах.
FROZEN_WITH_STOCK = ("unit", "purchase_factor", "is_integer")


def _save(db: Session, row, actor: Actor, action: str, payload: dict):
    try:
        with db.begin_nested():
            db.add(row)
            db.flush()
    except IntegrityError:
        raise OpError("duplicate_name", "запись с таким названием уже есть", 409) from None
    audit(db, actor, action, {"id": row.id, **{k: str(v) for k, v in payload.items()}})
    return row


def _apply(row, data: dict, fields: tuple) -> None:
    for key in fields:
        if key in data:
            setattr(row, key, data[key])


def _get(db: Session, model, row_id: int):
    row = db.get(model, row_id)
    if row is None:
        raise OpError("not_found", "запись не найдена", 404)
    return row


def _clean_material(db: Session, data: dict) -> dict:
    if "category_id" in data:
        _get(db, MaterialCategory, data["category_id"])
    try:
        if data.get("purchase_factor") is not None:
            data["purchase_factor"] = parse_qty(data["purchase_factor"])
        if data.get("min_stock") is not None:
            data["min_stock"] = parse_qty(data["min_stock"], is_integer=bool(data.get("is_integer")))
    except ValidationError as exc:
        raise OpError("validation", str(exc)) from None
    return data


def save_category(db: Session, actor: Actor, data: dict, row_id: int | None = None) -> MaterialCategory:
    row = _get(db, MaterialCategory, row_id) if row_id else MaterialCategory()
    _apply(row, data, CATEGORY_FIELDS)
    return _save(db, row, actor, "category.saved", data)


def save_material(db: Session, actor: Actor, data: dict, row_id: int | None = None) -> Material:
    data = _clean_material(db, dict(data))
    row = _get(db, Material, row_id) if row_id else Material()
    if row_id and any(k in data and data[k] != getattr(row, k) for k in FROZEN_WITH_STOCK):
        if db.execute(select(Batch.id).where(Batch.material_id == row_id).limit(1)).first():
            raise OpError("material_has_movements", "по материалу есть движения: единицу и коэффициент не менять", 409)
    _apply(row, data, MATERIAL_FIELDS)
    if not row.purchase_unit:
        row.purchase_unit = row.unit
    return _save(db, row, actor, "material.saved", data)


def save_supplier(db: Session, actor: Actor, data: dict, row_id: int | None = None) -> Supplier:
    row = _get(db, Supplier, row_id) if row_id else Supplier()
    _apply(row, data, SUPPLIER_FIELDS)
    return _save(db, row, actor, "supplier.saved", data)


def list_rows(db: Session, model, *, active_only: bool = False) -> list:
    query = select(model).order_by(model.name)
    if active_only and hasattr(model, "is_active"):
        query = query.where(model.is_active.is_(True))
    return list(db.execute(query).scalars())


def stock(db: Session, warehouse_id: int | None = None) -> dict[int, tuple[Decimal, Decimal]]:
    """Остаток по материалам: {material_id: (количество, сумма)} по живым партиям."""
    query = (select(Batch.material_id, func.sum(Batch.qty_remaining, type_=QTY),
                    func.sum(Batch.amount_remaining, type_=MONEY))
             .where(Batch.qty_remaining > 0).group_by(Batch.material_id))
    if warehouse_id:
        query = query.where(Batch.warehouse_id == warehouse_id)
    return {material_id: (Decimal(qty), Decimal(amount)) for material_id, qty, amount in db.execute(query)}

