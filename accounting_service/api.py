"""HTTP-маршруты сервиса учёта (`/v1`). Права проверяет ядро; здесь — токен,
автор, транзакция на запрос и перевод `OpError` в ответ с машинной причиной."""
import secrets
import uuid
from collections.abc import Iterator
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal
from urllib.parse import unquote

from fastapi import APIRouter, Depends, Header, HTTPException, Path, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from accounting_service.models import Material, MaterialCategory, Supplier, Unit
from accounting_service.ops import (catalog, deletions, exports, forms, inventory, issues, ledger, periods, purchases,
                                    receipts, reports)
from accounting_service.ops.common import Actor, OpError

Name = Field(min_length=1, max_length=300)
#: Префикс артикула категории: до 6 латинских букв/цифр — по-узбекски латиницей (решение владельца
#: 2026-12-12; USB-сканер в режиме клавиатуры кириллицу набирает неверно); пусто — без префикса.
SKU_PREFIX = r"^[A-Za-z0-9]{0,6}$"
#: Ручной артикул: латиница, цифры и `- . / _`, до 100 знаков; хранится заглавными. Иначе
#: «el-0001» и «EL-0001» или кириллическая «Е» в «ЕL-0001» прошли бы мимо уникальности.
SKU_MANUAL = r"^[A-Za-z0-9._/-]{0,100}$"
ShortName = Field(min_length=1, max_length=200)
# Границы int4: иначе огромный id даёт DataError и 500 вместо 404/422.
Id = Annotated[int, Field(gt=0, lt=2**31)]
PathId = Annotated[int, Path(gt=0, lt=2**31)]
Text = Field(default=None, max_length=2000)


def actor(request: Request, x_service_token: str = Header(default=""), x_actor_id: str = Header(default=""),
          x_actor_name: str = Header(default="")) -> Actor:
    token: str = request.app.state.service_token
    if not secrets.compare_digest(x_service_token.encode(), token.encode()):
        raise HTTPException(401, "Unauthorized service")
    if not (x_actor_id.isascii() and x_actor_id.isdigit()) or len(x_actor_id) > 64:
        raise HTTPException(400, "Actor required")
    # Снапшот ФИО уходит в журнал: управляющие символы из %0A/%00 — вон.
    name = "".join(ch for ch in unquote(x_actor_name) if ch.isprintable()).strip()[:200]
    return Actor(id=x_actor_id, name=name or f"user {x_actor_id}")


def session(request: Request) -> Iterator[Session]:
    """Транзакция на запрос: коммит при успехе, откат при любой ошибке."""
    with Session(request.app.state.engine, expire_on_commit=False) as db:
        try:
            yield db
            db.commit()
        except OpError as exc:
            db.rollback()
            raise HTTPException(exc.status, exc.detail()) from None
        except Exception:
            db.rollback()
            raise


# scope="function": коммит и перевод отказа в ответ — ДО отправки ответа. По
# умолчанию код после yield идёт уже после ответа: клиент получил бы 200 при
# упавшем коммите.
DB = Depends(session, scope="function")
router = APIRouter(prefix="/v1", dependencies=[Depends(actor)])


class Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class CategoryIn(BaseModel):
    name: str = ShortName
    account_code: str = Field(default="1010", pattern=r"^\d{4}$")
    prefix: str | None = Field(default=None, pattern=SKU_PREFIX)


class CategoryOut(Out):
    id: int
    name: str
    account_code: str
    prefix: str | None


class MaterialIn(BaseModel):
    name: str = Name
    name_uz: str | None = Field(default=None, max_length=300)
    sku: str | None = Field(default=None, pattern=SKU_MANUAL)
    category_id: Id
    unit: str = Field(min_length=1, max_length=30)
    purchase_unit: str | None = Field(default=None, max_length=30)
    purchase_factor: Decimal = Decimal("1")
    is_integer: bool = False
    min_stock: Decimal | None = None
    is_active: bool = True


class MaterialOut(Out):
    id: int
    name: str
    name_uz: str | None
    sku: str | None
    category_id: int
    unit: str
    purchase_unit: str
    purchase_factor: Decimal
    is_integer: bool
    min_stock: Decimal | None
    is_active: bool
    photo_media_id: int | None = None


class PhotoIn(BaseModel):
    media_id: Id | None


class UnitIn(BaseModel):
    name: str = Field(min_length=1, max_length=30)
    name_uz: str | None = Field(default=None, max_length=30)
    is_active: bool = True


class UnitOut(Out):
    id: int
    name: str
    name_uz: str | None
    is_active: bool


class SupplierIn(BaseModel):
    name: str = ShortName
    inn: str | None = Field(default=None, pattern=r"^\d{9,14}$")
    contacts: str | None = Text
    is_active: bool = True


class SupplierOut(Out):
    id: int
    name: str
    inn: str | None
    contacts: str | None
    is_active: bool


class StockRow(BaseModel):
    material_id: int
    qty: Decimal
    amount: Decimal


class ReceiptLineIn(BaseModel):
    material_id: Id
    qty: Decimal  # в единицах закупки
    amount: Decimal  # сумма строки с НДС (Р15)


class ReceiptIn(BaseModel):
    supplier_id: Id | None = None
    doc_number: str | None = Field(default=None, max_length=100)
    doc_date: date
    warehouse_id: Id | None = None
    attachment_media_ids: list[Id] = Field(default_factory=list, max_length=20)
    lines: list[ReceiptLineIn] = Field(max_length=receipts.MAX_LINES)
    purchase_id: Id | None = None


class ReceiptOut(Out):
    id: int
    purchase_id: int | None = None
    doc_date: date
    doc_number: str | None
    supplier_id: int | None
    reversal_of_doc_id: int | None
    low_stock: list[dict] = []  # только в ответе сторно (5.1)


class ReasonIn(BaseModel):
    reason: str = Field(min_length=3, max_length=500)


class IssueLineIn(BaseModel):
    line_id: uuid.UUID
    material_id: Id
    qty: Decimal


class PostingIn(BaseModel):
    posting_id: uuid.UUID
    doc_type: Literal["request", "object", "waste"]
    op_date: date
    warehouse_id: Id | None = None
    lines: list[IssueLineIn] = Field(max_length=issues.MAX_LINES)
    request_number: str | None = Field(default=None, max_length=20)
    yard_name: str | None = Field(default=None, max_length=200)
    building_name: str | None = Field(default=None, max_length=200)
    apartment: str | None = Field(default=None, max_length=50)
    executor_id: str | None = Field(default=None, max_length=64)
    executor_name: str | None = Field(default=None, max_length=200)
    object_kind: Literal["building", "yard", "general"] | None = None
    reason: str | None = Text
    cost_bearer: Literal["uk", "resident", "contractor_warranty"] = "uk"
    photo_media_ids: list[Id] = Field(default_factory=list, max_length=20)
    no_photo_reason: str | None = Text


class IssueOut(Out):
    id: int
    doc_type: str
    op_date: date
    material_id: int
    material_name: str
    unit: str
    qty: Decimal
    total_cost: Decimal
    request_number: str | None
    source_line_id: uuid.UUID | None
    reversal_of_issue_id: int | None
    cost_bearer: str
    actor_name: str
    building_name: str | None = None
    yard_name: str | None = None
    apartment: str | None = None
    executor_name: str | None = None


@router.get("/categories", response_model=list[CategoryOut])
def list_categories(db: Session = DB):
    return catalog.list_rows(db, MaterialCategory)


@router.post("/categories", response_model=CategoryOut)
def create_category(body: CategoryIn, who: Actor = Depends(actor), db: Session = DB):
    return catalog.save_category(db, who, body.model_dump())


@router.put("/categories/{row_id}", response_model=CategoryOut)
def update_category(row_id: PathId, body: CategoryIn, who: Actor = Depends(actor), db: Session = DB):
    return catalog.save_category(db, who, body.model_dump(exclude_unset=True), row_id)


@router.get("/materials", response_model=list[MaterialOut])
def list_materials(active_only: bool = False, db: Session = DB):
    return catalog.list_rows(db, Material, active_only=active_only)


@router.post("/materials", response_model=MaterialOut)
def create_material(body: MaterialIn, who: Actor = Depends(actor), db: Session = DB):
    return catalog.save_material(db, who, body.model_dump())


@router.put("/materials/{row_id}", response_model=MaterialOut)
def update_material(row_id: PathId, body: MaterialIn, who: Actor = Depends(actor), db: Session = DB):
    return catalog.save_material(db, who, body.model_dump(exclude_unset=True), row_id)


@router.get("/materials/{row_id}", response_model=MaterialOut)
def get_material(row_id: PathId, db: Session = DB):
    return catalog.get_row(db, Material, row_id)


@router.put("/materials/{row_id}/photo", response_model=MaterialOut)
def set_material_photo(row_id: PathId, body: PhotoIn, who: Actor = Depends(actor), db: Session = DB):
    return catalog.set_material_photo(db, who, row_id, body.media_id)


@router.get("/units", response_model=list[UnitOut])
def list_units(db: Session = DB):
    return catalog.list_rows(db, Unit)


@router.post("/units", response_model=UnitOut)
def create_unit(body: UnitIn, who: Actor = Depends(actor), db: Session = DB):
    return catalog.save_unit(db, who, body.model_dump())


@router.put("/units/{row_id}", response_model=UnitOut)
def update_unit(row_id: PathId, body: UnitIn, who: Actor = Depends(actor), db: Session = DB):
    return catalog.save_unit(db, who, body.model_dump(exclude_unset=True), row_id)


@router.get("/suppliers", response_model=list[SupplierOut])
def list_suppliers(db: Session = DB):
    return catalog.list_rows(db, Supplier)


@router.post("/suppliers", response_model=SupplierOut)
def create_supplier(body: SupplierIn, who: Actor = Depends(actor), db: Session = DB):
    return catalog.save_supplier(db, who, body.model_dump())


@router.put("/suppliers/{row_id}", response_model=SupplierOut)
def update_supplier(row_id: PathId, body: SupplierIn, who: Actor = Depends(actor), db: Session = DB):
    return catalog.save_supplier(db, who, body.model_dump(exclude_unset=True), row_id)


@router.get("/stock", response_model=list[StockRow])
def get_stock(warehouse_id: int | None = None, db: Session = DB):
    return [StockRow(material_id=mid, qty=qty, amount=amount)
            for mid, (qty, amount) in sorted(catalog.stock(db, warehouse_id).items())]


@router.post("/receipts", response_model=ReceiptOut)
def post_receipt(body: ReceiptIn, who: Actor = Depends(actor), db: Session = DB):
    return receipts.post_receipt(db, who, body.model_dump())


@router.post("/receipts/{doc_id}/reverse", response_model=ReceiptOut)
def reverse_receipt(doc_id: PathId, body: ReasonIn, who: Actor = Depends(actor), db: Session = DB):
    reversal, low = receipts.reverse_receipt(db, who, doc_id, body.reason)
    return {**ReceiptOut.model_validate(reversal).model_dump(), "low_stock": low}


class RedateIn(ReasonIn):
    doc_date: date


# Перенос даты прихода (решение владельца 2026-12-12). Право — в ядре (`accounting.receipts.redate`).
@router.post("/receipts/{doc_id}/redate")
def redate_receipt(doc_id: PathId, body: RedateIn, who: Actor = Depends(actor), db: Session = DB):
    doc = receipts.redate_receipt(db, who, doc_id, body.doc_date, body.reason)
    return {"doc_id": doc.id, "doc_date": doc.doc_date}


@router.post("/issues/post")
def post_issues(body: PostingIn, who: Actor = Depends(actor), db: Session = DB):
    return issues.post_issues(db, who, body.model_dump())


@router.get("/issues/postings/{posting_id}")
def get_posting(posting_id: uuid.UUID, db: Session = DB):
    result = issues.get_posting(db, posting_id)
    if result is None:
        raise HTTPException(404, {"code": "posting_not_found", "message": "проведения с этим ключом не было"})
    return result


@router.get("/issues", response_model=list[IssueOut])
def list_issues(request_number: str | None = Query(default=None, min_length=1, max_length=20),
                date_from: date | None = None, date_to: date | None = None,
                doc_type: list[Literal["request", "object", "waste", "shortage"]] | None = Query(default=None),
                db: Session = DB):
    """Списания заявки — или за период (печатные акты, 4.4), не то и другое сразу."""
    if request_number and (date_from or date_to or doc_type):
        raise HTTPException(422, {"code": "validation", "message": "номер заявки или период — что-то одно"})
    if request_number:
        return issues.issues_for_request(db, request_number)
    if date_from is None or date_to is None:
        raise HTTPException(422, {"code": "validation", "message": "нужен номер заявки или период"})
    return forms.issues(db, date_from, date_to, doc_type)


@router.post("/issues/{issue_id}/reverse", response_model=IssueOut)
def reverse_issue(issue_id: PathId, body: ReasonIn, who: Actor = Depends(actor), db: Session = DB):
    return issues.reverse_issue(db, who, issue_id, body.reason)


# Удаление ошибочных записей (решение владельца 2026-12-12). Право проверяет
# ядро (`accounting.records.delete`, только суперадмин); здесь — правила учёта.
@router.post("/issues/{issue_id}/delete")
def delete_issue(issue_id: PathId, body: ReasonIn, who: Actor = Depends(actor), db: Session = DB):
    deletions.delete_issue(db, who, issue_id, body.reason)
    return {"deleted": True}


@router.post("/receipts/{doc_id}/delete")
def delete_receipt(doc_id: PathId, body: ReasonIn, who: Actor = Depends(actor), db: Session = DB):
    deletions.delete_receipt(db, who, doc_id, body.reason)
    return {"deleted": True}


@router.delete("/materials/{row_id}")
def delete_material(row_id: PathId, who: Actor = Depends(actor), db: Session = DB):
    return {"result": deletions.delete_material(db, who, row_id)}


@router.delete("/categories/{row_id}")
def delete_category(row_id: PathId, who: Actor = Depends(actor), db: Session = DB):
    return {"result": deletions.delete_category(db, who, row_id)}


@router.delete("/suppliers/{row_id}")
def delete_supplier(row_id: PathId, who: Actor = Depends(actor), db: Session = DB):
    return {"result": deletions.delete_supplier(db, who, row_id)}


class PurchaseLineIn(BaseModel):
    material_id: Id
    qty: Decimal  # в единицах закупки
    price: Decimal | None = None  # за единицу закупки, оценка
    source_kind: Literal["request", "deficit", "stock_up"]
    source_ref: str | None = Field(default=None, max_length=20)


class PurchaseIn(BaseModel):
    supplier_id: Id | None = None
    comment: str | None = Text
    lines: list[PurchaseLineIn] = Field(max_length=purchases.MAX_LINES)


class PurchaseLineOut(BaseModel):
    id: int
    material_id: int
    material_name: str
    sku: str | None
    purchase_unit: str
    qty: Decimal
    qty_received: Decimal
    price: Decimal | None
    source_kind: str
    source_ref: str | None


class PurchaseOut(BaseModel):
    id: int
    status: str
    supplier_id: int | None
    supplier_name: str | None
    total_amount: Decimal
    comment: str | None
    actor_name: str
    approved_by: str | None
    created_at: datetime
    lines: list[PurchaseLineOut]


class DeficitRow(BaseModel):
    material_id: int
    name: str
    unit: str
    purchase_unit: str
    purchase_factor: Decimal
    stock: Decimal
    on_order: Decimal
    min_stock: Decimal
    deficit: Decimal


class DeficitOut(BaseModel):
    deficit: list[DeficitRow]
    ordered_requests: list[str]


@router.get("/purchases", response_model=list[PurchaseOut])
def list_purchases(status: Literal["draft", "pending_approval", "approved", "closed"] | None = None,
                   db: Session = DB):
    return purchases.list_purchases(db, status)


@router.get("/purchases/deficit", response_model=DeficitOut)
def purchase_deficit(db: Session = DB):
    return purchases.deficit(db)


# после /purchases/deficit: иначе «deficit» ловится как id
@router.get("/purchases/{purchase_id}", response_model=PurchaseOut)
def get_purchase(purchase_id: PathId, db: Session = DB):
    return purchases.view(db, purchases.get(db, purchase_id))


@router.post("/purchases", response_model=PurchaseOut)
def create_purchase(body: PurchaseIn, who: Actor = Depends(actor), db: Session = DB):
    return purchases.view(db, purchases.save(db, who, body.model_dump()))


@router.put("/purchases/{purchase_id}", response_model=PurchaseOut)
def update_purchase(purchase_id: PathId, body: PurchaseIn, who: Actor = Depends(actor), db: Session = DB):
    return purchases.view(db, purchases.save(db, who, body.model_dump(), purchase_id))


@router.post("/purchases/{purchase_id}/{action}", response_model=PurchaseOut)
def purchase_action(purchase_id: PathId, action: Literal["submit", "approve", "return", "close"],
                    body: ReasonIn | None = None, who: Actor = Depends(actor), db: Session = DB):
    if action == "return":
        if body is None:
            raise HTTPException(422, {"code": "reason_required", "message": "укажите причину"})
        row = purchases.send_back(db, who, purchase_id, body.reason)
    else:
        row = {"submit": purchases.submit, "approve": purchases.approve, "close": purchases.close}[action](
            db, who, purchase_id)
    return purchases.view(db, row)


class InventoryLineOut(BaseModel):
    material_id: int
    material_name: str
    unit: str
    is_integer: bool
    qty_book: Decimal
    qty_in_requests: Decimal | None
    qty_fact: Decimal | None
    surplus_decision: str | None
    surplus_price: Decimal | None


class InventoryOut(BaseModel):
    id: int
    status: str
    warehouse_id: int
    started_by_name: str
    started_at: datetime
    closed_at: datetime | None
    abort_reason: str | None
    lines: list[InventoryLineOut]
    low_stock: list[dict] = []  # только в ответе проведения (5.1)


class InventoryStartIn(BaseModel):
    warehouse_id: Id | None = None


class FactIn(BaseModel):
    material_id: Id
    qty_fact: Decimal | None


class FactsIn(BaseModel):
    facts: list[FactIn] = Field(max_length=2000)


class InRequestsIn(BaseModel):
    material_id: Id
    qty: Decimal = Field(ge=0)


class SurplusDecisionIn(BaseModel):
    material_id: Id
    decision: Literal["post", "ignore"]
    price: Decimal | None = None


class InventoryPostIn(BaseModel):
    in_requests: list[InRequestsIn] = Field(default_factory=list, max_length=2000)
    decisions: list[SurplusDecisionIn] = Field(default_factory=list, max_length=2000)


@router.get("/inventories", response_model=list[InventoryOut])
def list_inventories(db: Session = DB):
    return [inventory.view(db, row, with_lines=False) for row in inventory.list_inventories(db)]


@router.get("/inventories/{inventory_id}", response_model=InventoryOut)
def get_inventory(inventory_id: PathId, db: Session = DB):
    return inventory.view(db, inventory.get(db, inventory_id))


@router.post("/inventories", response_model=InventoryOut)
def start_inventory(body: InventoryStartIn, who: Actor = Depends(actor), db: Session = DB):
    return inventory.view(db, inventory.start(db, who, body.warehouse_id))


@router.put("/inventories/{inventory_id}/facts", response_model=InventoryOut)
def set_facts(inventory_id: PathId, body: FactsIn, who: Actor = Depends(actor), db: Session = DB):
    return inventory.view(db, inventory.set_facts(db, who, inventory_id, body.model_dump()["facts"]))


@router.post("/inventories/{inventory_id}/post", response_model=InventoryOut)
def post_inventory(inventory_id: PathId, body: InventoryPostIn, who: Actor = Depends(actor), db: Session = DB):
    in_requests = {row.material_id: row.qty for row in body.in_requests}
    decisions = {row.material_id: row.model_dump() for row in body.decisions}
    posted, low = inventory.post(db, who, inventory_id, in_requests, decisions)
    return {**inventory.view(db, posted), "low_stock": low}


@router.post("/inventories/{inventory_id}/abort", response_model=InventoryOut)
def abort_inventory(inventory_id: PathId, body: ReasonIn, who: Actor = Depends(actor), db: Session = DB):
    return inventory.view(db, inventory.abort(db, who, inventory_id, body.reason))


# --- бухгалтерия (4.1): правила проводок, пересборка, регистры ------------------

Account = Field(pattern=r"^\d{4,10}$")


class PostingRuleOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    op_type: str
    purpose: str
    debit: str
    credit: str


class PostingRuleIn(BaseModel):
    debit: str = Account
    credit: str = Account


class RebuildIn(BaseModel):
    month: date


class EntryOut(BaseModel):
    id: int
    op_date: date
    debit: str
    credit: str
    amount: Decimal
    source_type: str
    source_id: int
    material_id: int | None
    material_name: str | None
    warehouse_id: int | None
    supplier_id: int | None
    request_number: str | None
    yard_name: str | None
    building_name: str | None
    reversal_of: int | None


class JournalOut(BaseModel):
    entries: list[EntryOut]
    has_more: bool


class TurnoverOut(BaseModel):
    opening: Decimal
    debit: Decimal
    credit: Decimal
    closing: Decimal


class CardOut(TurnoverOut):
    account: str
    entries: list[EntryOut]
    truncated: bool


class BalanceRow(TurnoverOut):
    material_id: int | None
    material_name: str | None


class BalanceOut(BaseModel):
    account: str
    rows: list[BalanceRow]
    total: TurnoverOut


@router.get("/posting-rules", response_model=list[PostingRuleOut])
def list_posting_rules(db: Session = DB):
    return ledger.rules(db)


@router.put("/posting-rules/{rule_id}", response_model=PostingRuleOut)
def set_posting_rule(rule_id: PathId, body: PostingRuleIn, who: Actor = Depends(actor), db: Session = DB):
    return ledger.set_rule(db, who, rule_id, body.debit, body.credit)


@router.post("/ledger/rebuild")
def rebuild_ledger(body: RebuildIn, who: Actor = Depends(actor), db: Session = DB):
    return {"changed": ledger.rebuild(db, who, body.month)}


@router.get("/ledger/journal", response_model=JournalOut)
def ledger_journal(date_from: date, date_to: date, account: str | None = Query(default=None, max_length=10),
                   offset: int = Query(default=0, ge=0, le=1_000_000), db: Session = DB):
    return ledger.journal(db, date_from, date_to, account, offset)


@router.get("/ledger/card", response_model=CardOut)
def ledger_card(account: str = Query(max_length=10), date_from: date = Query(), date_to: date = Query(),
                db: Session = DB):
    return ledger.account_card(db, account, date_from, date_to)


@router.get("/ledger/balance", response_model=BalanceOut)
def ledger_balance(date_from: date, date_to: date, account: str = Query(default="1010", max_length=10),
                   db: Session = DB):
    return ledger.balance_by_material(db, account, date_from, date_to)


# --- закрытие месяца (4.2) ----------------------------------------------------

class PeriodOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    month: date
    closed_at: datetime | None
    closed_by: str | None
    reopen_log: list


class MonthIn(BaseModel):
    month: date


class ReopenIn(MonthIn):
    reason: str = Field(min_length=3, max_length=500)


@router.get("/periods", response_model=list[PeriodOut])
def list_periods(db: Session = DB):
    return periods.list_periods(db)


@router.get("/periods/blockers")
def period_blockers(month: date, db: Session = DB):
    return {"blockers": periods.blockers(db, month)}


@router.post("/periods/close", response_model=PeriodOut)
def close_period(body: MonthIn, who: Actor = Depends(actor), db: Session = DB):
    return periods.close(db, who, body.month)


@router.post("/periods/reopen", response_model=PeriodOut)
def reopen_period(body: ReopenIn, who: Actor = Depends(actor), db: Session = DB):
    return periods.reopen(db, who, body.month, body.reason)


# --- выгрузка в «PROFK Учёт» и сверка с ЭСФ (4.3) -------------------------------

class ExportBatchOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    month: date
    version: int
    created_by: str
    created_at: datetime


class ExportEntry(BaseModel):
    id: int
    op_date: date
    debit: str
    credit: str
    amount: Decimal
    source_type: str
    source_id: int
    reversal_of: int | None
    material: str | None
    supplier: str | None
    supplier_inn: str | None
    request_number: str | None
    building: str | None
    yard: str | None


class ReceiptRow(BaseModel):
    doc_id: int
    doc_date: date
    doc_number: str | None
    supplier: str | None
    supplier_inn: str | None
    amount: Decimal
    reversal_of_doc_id: int | None


class ExportOut(BaseModel):
    month: date
    version: int
    created_at: datetime
    created_by: str
    closed_at: datetime
    entries: list[ExportEntry]
    receipts: list[ReceiptRow]


@router.get("/exports", response_model=list[ExportBatchOut])
def list_exports(db: Session = DB):
    return exports.list_exports(db)


@router.post("/exports", response_model=ExportOut)
def create_export(body: MonthIn, who: Actor = Depends(actor), db: Session = DB):
    return exports.export(db, who, body.month)


@router.get("/reports/receipts", response_model=list[ReceiptRow])
def receipts_report(date_from: date, date_to: date, db: Session = DB):
    return exports.receipts(db, date_from, date_to)


# --- печатные формы (4.4) ---------------------------------------------------------

class ReceiptFormLine(BaseModel):
    material: str
    unit: str
    qty: Decimal
    amount: Decimal


class ReceiptFormOut(BaseModel):
    id: int
    doc_type: str
    doc_date: date
    doc_number: str | None
    supplier: str | None
    supplier_inn: str | None
    reversal_of_doc_id: int | None
    warehouse: str | None
    lines: list[ReceiptFormLine]


@router.get("/receipts/{doc_id}", response_model=ReceiptFormOut)
def get_receipt(doc_id: PathId, db: Session = DB):
    return forms.receipt(db, doc_id)


# --- отчёты (4.6) ------------------------------------------------------------------

class TurnoverRow(BaseModel):
    material_id: int
    material: str
    unit: str
    opening_qty: Decimal
    opening_amount: Decimal
    in_qty: Decimal
    in_amount: Decimal
    out_qty: Decimal
    out_amount: Decimal
    closing_qty: Decimal
    closing_amount: Decimal


class ConsumptionRow(BaseModel):
    key: str
    amount: Decimal
    requests: int


class ExecutorSignalRow(BaseModel):
    executor: str
    amount: Decimal
    waste_amount: Decimal
    own_issues: int
    no_photo_issues: int


class RequestCostsIn(BaseModel):
    request_numbers: list[Annotated[str, Field(min_length=1, max_length=20)]] = Field(min_length=1, max_length=1000)


@router.get("/reports/turnover", response_model=list[TurnoverRow])
def turnover_report(date_from: date, date_to: date, db: Session = DB):
    return reports.turnover(db, date_from, date_to)


@router.get("/reports/consumption", response_model=list[ConsumptionRow])
def consumption_report(date_from: date, date_to: date,
                       group: Literal["object", "executor", "category", "doc_type"], db: Session = DB):
    return reports.consumption(db, date_from, date_to, group)


@router.get("/reports/executor-signals", response_model=list[ExecutorSignalRow])
def executor_signals_report(date_from: date, date_to: date, db: Session = DB):
    return reports.executor_signals(db, date_from, date_to)


@router.post("/reports/request-costs", response_model=dict[str, Decimal])
def request_costs_report(body: RequestCostsIn, db: Session = DB):
    return reports.request_costs(db, body.request_numbers)
