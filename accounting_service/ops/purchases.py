"""Закупки инженера (design, развилка 7; Р31): `draft` → `pending_approval` →
`approved` → `closed`.

Позиции — в единицах закупки с ценой за единицу закупки (оценка, не учёт).
Источник позиции — снапшот: `request` + номер заявки, `deficit`, `stock_up`.
Утверждение: сумма не больше порога `ACCOUNTING_PURCHASE_THRESHOLD` и все цены
указаны → утверждена сразу; порога нет → менеджер утверждает любую (И6).
Приход по закупке набирает `qty_received`; всё принято → `closed`.
"""
import os
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from accounting_service.core.fifo import ValidationError, money, parse_amount, parse_qty, to_stock_qty
from accounting_service.models import QTY, Material, Purchase, PurchaseLine, Supplier
from accounting_service.ops.catalog import stock
from accounting_service.ops.common import Actor, OpError, audit

MAX_LINES = 200
SOURCES = ("request", "deficit", "stock_up")
OPEN = ("draft", "pending_approval", "approved")


def threshold() -> Decimal | None:
    """Порог утверждения; проверяется при старте (`create_app`)."""
    raw = os.getenv("ACCOUNTING_PURCHASE_THRESHOLD", "").strip()
    return parse_amount(raw) if raw else None


def _lines(db: Session, lines: list[dict]) -> list[PurchaseLine]:
    if not lines or len(lines) > MAX_LINES:
        raise OpError("validation", f"в закупке от 1 до {MAX_LINES} позиций")
    result = []
    for line in lines:
        material = db.get(Material, line["material_id"])
        if material is None or not material.is_active:
            raise OpError("material_not_found", "материал не найден или выключен", 404,
                          {"material_id": line["material_id"]})
        source, ref = line["source_kind"], (line.get("source_ref") or None)
        if source not in SOURCES or (source == "request") != bool(ref):
            raise OpError("validation", "источник позиции: заявка с номером, дефицит или впрок")
        try:
            qty = parse_qty(line["qty"])
            to_stock_qty(qty, material.purchase_factor, is_integer=material.is_integer)
            price = parse_amount(line["price"]) if line.get("price") is not None else None
        except ValidationError as exc:
            raise OpError("validation", f"{material.name}: {exc}", extra={"material_id": material.id}) from None
        result.append(PurchaseLine(material_id=material.id, qty=qty, price=price, source_kind=source,
                                   source_ref=ref))
    return result


def _total(lines: list[PurchaseLine]) -> Decimal:
    total = sum((line.qty * line.price for line in lines if line.price is not None), Decimal(0))
    try:
        return parse_amount(money(total))
    except ValidationError:
        raise OpError("validation", "сумма закупки слишком большая") from None


def _purchase_qty(value: Decimal) -> Decimal:
    """Единицы закупки к шагу колонки: в памяти то же, что потом прочитают из БД."""
    return value.quantize(Decimal("0.001"))


def get(db: Session, purchase_id: int, *, lock: bool = False) -> Purchase:
    query = select(Purchase).where(Purchase.id == purchase_id)
    purchase = db.execute(query.with_for_update() if lock else query).scalar_one_or_none()
    if purchase is None:
        raise OpError("not_found", "закупка не найдена", 404)
    return purchase


def _expect(purchase: Purchase, *statuses: str) -> None:
    if purchase.status not in statuses:
        raise OpError("purchase_wrong_status", "закупка в другом статусе", 409, {"status": purchase.status})


def _supplier(db: Session, supplier_id: int | None) -> None:
    if supplier_id and db.get(Supplier, supplier_id) is None:
        raise OpError("supplier_not_found", "поставщик не найден", 404)


def save(db: Session, actor: Actor, data: dict, purchase_id: int | None = None) -> Purchase:
    """Создать черновик или заменить шапку и позиции черновика."""
    _supplier(db, data.get("supplier_id"))
    lines = _lines(db, data["lines"])
    if purchase_id is None:
        purchase = Purchase(status="draft", actor_id=actor.id, actor_name=actor.name)
        db.add(purchase)
    else:
        purchase = get(db, purchase_id, lock=True)
        _expect(purchase, "draft")
        for old in db.execute(select(PurchaseLine).where(PurchaseLine.purchase_id == purchase.id)).scalars():
            db.delete(old)
    purchase.supplier_id = data.get("supplier_id")
    purchase.comment = data.get("comment")
    purchase.total_amount = _total(lines)
    db.flush()
    for line in lines:
        line.purchase_id = purchase.id
        db.add(line)
    audit(db, actor, "purchase.saved", {"purchase_id": purchase.id, "lines": len(lines)})
    return purchase


def submit(db: Session, actor: Actor, purchase_id: int) -> Purchase:
    purchase = get(db, purchase_id, lock=True)
    _expect(purchase, "draft")
    limit = threshold()
    # Цены вводит сам инженер (оценка): нулевая цена автоутверждения не даёт.
    priced = all(line.price is not None and line.price > 0 for line in _purchase_lines(db, purchase.id))
    if limit is not None and priced and purchase.total_amount <= limit:
        purchase.status = "approved"
        purchase.approved_by, purchase.approved_at = "auto", datetime.now(timezone.utc)
    else:
        purchase.status = "pending_approval"
    audit(db, actor, "purchase.submitted", {"purchase_id": purchase.id, "status": purchase.status,
                                            "total": str(purchase.total_amount),
                                            "threshold": None if limit is None else str(limit)})
    return purchase


def approve(db: Session, actor: Actor, purchase_id: int) -> Purchase:
    purchase = get(db, purchase_id, lock=True)
    _expect(purchase, "pending_approval")
    purchase.status = "approved"
    purchase.approved_by, purchase.approved_at = actor.id, datetime.now(timezone.utc)
    audit(db, actor, "purchase.approved", {"purchase_id": purchase.id})
    return purchase


def send_back(db: Session, actor: Actor, purchase_id: int, reason: str) -> Purchase:
    """Менеджер вернул на доработку — снова черновик."""
    purchase = get(db, purchase_id, lock=True)
    _expect(purchase, "pending_approval")
    purchase.status = "draft"
    audit(db, actor, "purchase.returned", {"purchase_id": purchase.id, "reason": reason})
    return purchase


def close(db: Session, actor: Actor, purchase_id: int) -> Purchase:
    """Закрыть вручную (недопоставка или отказ от черновика)."""
    purchase = get(db, purchase_id, lock=True)
    _expect(purchase, "draft", "approved")
    purchase.status = "closed"
    audit(db, actor, "purchase.closed", {"purchase_id": purchase.id})
    return purchase


def _purchase_lines(db: Session, purchase_id: int) -> list[PurchaseLine]:
    return list(db.execute(select(PurchaseLine).where(PurchaseLine.purchase_id == purchase_id)
                           .order_by(PurchaseLine.id)).scalars())


def view(db: Session, purchase: Purchase) -> dict:
    materials = {m.id: m for m in db.execute(select(Material).where(Material.id.in_(
        select(PurchaseLine.material_id).where(PurchaseLine.purchase_id == purchase.id)))).scalars()}
    supplier = db.get(Supplier, purchase.supplier_id) if purchase.supplier_id else None
    return {
        "id": purchase.id, "status": purchase.status, "supplier_id": purchase.supplier_id,
        "supplier_name": supplier.name if supplier else None, "total_amount": purchase.total_amount,
        "comment": purchase.comment, "actor_name": purchase.actor_name, "approved_by": purchase.approved_by,
        "created_at": purchase.created_at,
        "lines": [{"id": line.id, "material_id": line.material_id, "material_name": materials[line.material_id].name,
                   "sku": materials[line.material_id].sku, "purchase_unit": materials[line.material_id].purchase_unit,
                   "qty": line.qty, "qty_received": line.qty_received, "price": line.price,
                   "source_kind": line.source_kind, "source_ref": line.source_ref}
                  for line in _purchase_lines(db, purchase.id)],
    }


def list_purchases(db: Session, status: str | None = None) -> list[dict]:
    query = select(Purchase).order_by(Purchase.id.desc()).limit(200)
    if status:
        query = query.where(Purchase.status == status)
    return [view(db, purchase) for purchase in db.execute(query).scalars()]


def deficit(db: Session) -> dict:
    """Ниже минимума (за вычетом заказанного) и номера заявок, уже взятых в закупку."""
    on_order = dict(db.execute(
        # перепоставка по одной позиции не гасит недопоставку по другой
        select(PurchaseLine.material_id, func.sum(case(
            (PurchaseLine.qty > PurchaseLine.qty_received, PurchaseLine.qty - PurchaseLine.qty_received),
            else_=0), type_=QTY))
        .join(Purchase, Purchase.id == PurchaseLine.purchase_id)
        .where(Purchase.status.in_(OPEN)).group_by(PurchaseLine.material_id)).tuples().all())
    current = stock(db)
    rows = []
    for material in db.execute(select(Material).where(Material.is_active.is_(True), Material.min_stock.is_not(None))
                               .order_by(Material.name)).scalars():
        ordered = max(Decimal(on_order.get(material.id) or 0), Decimal(0)) * material.purchase_factor
        have = current.get(material.id, (Decimal(0), Decimal(0)))[0]
        min_stock = material.min_stock or Decimal(0)  # NULL отсечён запросом
        if have + ordered < min_stock:
            rows.append({"material_id": material.id, "name": material.name, "unit": material.unit,
                         "purchase_unit": material.purchase_unit, "purchase_factor": material.purchase_factor,
                         "stock": have, "on_order": ordered, "min_stock": min_stock,
                         "deficit": min_stock - have - ordered})
    ordered_requests = sorted({ref for (ref,) in db.execute(
        select(PurchaseLine.source_ref).join(Purchase, Purchase.id == PurchaseLine.purchase_id)
        .where(Purchase.status.in_(OPEN), PurchaseLine.source_kind == "request"))})
    return {"deficit": rows, "ordered_requests": ordered_requests}


def receive(db: Session, purchase_id: int, received: list[tuple[int, Decimal]]) -> None:
    """Приход по закупке: зачесть количества (в единицах закупки) по позициям."""
    purchase = get(db, purchase_id, lock=True)
    _expect(purchase, "approved")
    lines = _purchase_lines(db, purchase.id)
    for material_id, qty in received:
        qty = _purchase_qty(qty)
        own = [line for line in lines if line.material_id == material_id]
        if not own:
            raise OpError("not_in_purchase", "материала нет в закупке", extra={"material_id": material_id})
        for line in own:  # сначала закрываем недопринятые позиции, остаток — на последнюю
            take = qty if line is own[-1] else min(qty, max(line.qty - line.qty_received, Decimal(0)))
            line.qty_received += take
            qty -= take
    if all(line.qty_received >= line.qty for line in lines):
        purchase.status = "closed"


def unreceive(db: Session, purchase_id: int, returned: list[tuple[int, Decimal]]) -> None:
    """Сторно прихода по закупке: вернуть принятое. Закрытая приходом (всё было
    принято) снова `approved`; закрытая вручную с недопоставкой остаётся закрытой."""
    purchase = get(db, purchase_id, lock=True)
    lines = _purchase_lines(db, purchase.id)
    closed_by_receipt = purchase.status == "closed" and all(line.qty_received >= line.qty for line in lines)
    for material_id, qty in returned:
        qty = _purchase_qty(qty)
        for line in reversed([line for line in lines if line.material_id == material_id]):
            take = min(qty, line.qty_received)
            line.qty_received -= take
            qty -= take
    if closed_by_receipt and any(line.qty_received < line.qty for line in lines):
        purchase.status = "approved"
