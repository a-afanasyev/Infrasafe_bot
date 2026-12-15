"""Схемы прокси учёта материалов. Два набора: с ценами и без (R4).

Правило: модель с суффиксом `Public` — то, что можно отдать исполнителю и
жителю; денежных полей в ней нет. Исполнительские эндпоинты собирают ответ
ТОЛЬКО из `*Public`-моделей — `response_model` отрежет всё лишнее, даже если
сервис пришлёт цены. Гейт: tests/api/test_accounting_proxy.py.

Входные модели повторяют границы сервиса: лишнее отсекается здесь, до сети.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

#: Подстроки имён полей, по которым поле считается денежным.
MONEY_FIELD_MARKERS = ("price", "amount", "cost", "total", "sum")

Id = Annotated[int, Field(gt=0, lt=2**31)]
MediaIds = Annotated[list[Id], Field(default_factory=list, max_length=20)]


class AccountingStatusOut(BaseModel):
    mode: Literal["prepare", "live"]
    service: Literal["ok", "unavailable"]
    ledger: bool = False  # бухгалтерия (ACCOUNTING_LEDGER_ENABLED)
    signers: dict[str, str | list[str]] = {}  # подписанты печатных форм (ACCOUNTING_FORM_SIGNERS)


Account = Annotated[str, Field(pattern=r"^\d{4,10}$")]


class PostingRuleIn(BaseModel):
    debit: Account
    credit: Account


class MonthIn(BaseModel):
    month: date


class RequestCardOut(BaseModel):
    """Заявка для учётной панели — без ФИО и телефона жителя (Р49)."""

    request_number: str
    category: str
    status: str
    address: Optional[str]
    description: str
    executor_name: Optional[str]
    created_at: Optional[datetime]
    executed_at: Optional[datetime]
    completed_at: Optional[datetime]


class ExportIn(MonthIn):
    format: Literal["xlsx", "json"] = "xlsx"


class ReopenIn(MonthIn):
    reason: str = Field(min_length=3, max_length=500)


class MaterialPublic(BaseModel):
    """Позиция каталога для мастера: название, единица, свободный остаток."""

    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    unit: str
    is_integer: bool
    free_qty: Decimal


class CategoryIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    account_code: str = Field(default="1010", pattern=r"^\d{4}$")
    # Префикс артикула: «<префикс>-0001» у позиций категории, латиницей по-узбекски (решение владельца 2026-12-12).
    prefix: Optional[str] = Field(default=None, pattern=r"^[A-Za-z0-9]{0,6}$")


class MaterialIn(BaseModel):
    name: str = Field(min_length=1, max_length=300)
    name_uz: Optional[str] = Field(default=None, max_length=300)
    # Ручной артикул: латиница, цифры и `- . / _` (сервис хранит заглавными — уникальность без учёта регистра).
    sku: Optional[str] = Field(default=None, pattern=r"^[A-Za-z0-9._/-]{0,100}$")
    category_id: Id
    unit: str = Field(min_length=1, max_length=30)
    purchase_unit: Optional[str] = Field(default=None, max_length=30)
    purchase_factor: Decimal = Field(default=Decimal("1"), gt=0, le=Decimal("999999.999"))
    is_integer: bool = False
    min_stock: Optional[Decimal] = Field(default=None, ge=0, le=Decimal("999999999.999"))
    is_active: bool = True


class UnitIn(BaseModel):
    name: str = Field(min_length=1, max_length=30)
    name_uz: Optional[str] = Field(default=None, max_length=30)
    is_active: bool = True


class SupplierIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    inn: Optional[str] = Field(default=None, pattern=r"^\d{9,14}$")
    contacts: Optional[str] = Field(default=None, max_length=2000)
    is_active: bool = True


class ReceiptLineIn(BaseModel):
    material_id: Id
    qty: Decimal = Field(gt=0, le=Decimal("999999.999"))
    amount: Decimal = Field(ge=0, le=Decimal("999999999999.99"))


class ReceiptIn(BaseModel):
    purchase_id: Optional[Id] = None
    supplier_id: Optional[Id] = None
    doc_number: Optional[str] = Field(default=None, max_length=100)
    doc_date: date
    attachment_media_ids: MediaIds
    lines: list[ReceiptLineIn] = Field(min_length=1, max_length=200)


class ReasonIn(BaseModel):
    reason: str = Field(min_length=3, max_length=500)


class RedateIn(ReasonIn):
    """Перенос даты прихода: новая дата + причина (в журнал)."""
    doc_date: date


class ObjectIssueLineIn(BaseModel):
    material_id: Id
    qty: Decimal = Field(gt=0, le=Decimal("999999.999"))


class ObjectIssueIn(BaseModel):
    object_kind: Literal["building", "yard", "general"]
    building_name: Optional[str] = Field(default=None, max_length=200)
    yard_name: Optional[str] = Field(default=None, max_length=200)
    reason: str = Field(min_length=3, max_length=2000)
    op_date: Optional[date] = None
    photo_media_ids: MediaIds
    no_photo_reason: Optional[str] = Field(default=None, max_length=2000)
    lines: list[ObjectIssueLineIn] = Field(min_length=1, max_length=100)
    #: Ключ повтора формы: тот же ключ — тот же результат, а не второе списание.
    client_key: Optional[uuid.UUID] = None


class UnresolvedOut(BaseModel):
    """Позиция «нет в справочнике» для разбора — цен нет, это ещё не списание."""

    line_id: str
    request_number: str
    name: str
    qty: Decimal
    executed_at: Optional[datetime]
    address: Optional[str]


class ResolveIn(BaseModel):
    outcome: Literal["material", "old_stock", "rejected"]
    material_id: Optional[Id] = None
    qty: Optional[str] = Field(default=None, max_length=20)


class WasteOut(BaseModel):
    """Обрезок на решение: без денег — себестоимость появится в операции `waste`."""

    line_id: str
    request_number: str
    material_id: Optional[int]
    name: str
    unit: Optional[str]
    qty: Decimal
    photo_media_id: Optional[int]
    created_at: Optional[datetime]
    address: Optional[str]


class WasteDecisionIn(BaseModel):
    decision: Literal["confirm", "reject"]
    qty: Optional[str] = Field(default=None, max_length=20)


class PurchaseLineIn(BaseModel):
    material_id: Id
    qty: Decimal  # в единицах закупки
    price: Optional[Decimal] = None  # за единицу закупки, оценка
    source_kind: Literal["request", "deficit", "stock_up"]
    source_ref: Optional[str] = Field(default=None, max_length=20)


class PurchaseIn(BaseModel):
    supplier_id: Optional[Id] = None
    comment: Optional[str] = Field(default=None, max_length=2000)
    lines: list[PurchaseLineIn] = Field(min_length=1, max_length=200)


class RequestNeedOut(BaseModel):
    line_id: str
    request_number: str
    material_id: Optional[int]
    material_name: str
    unit: Optional[str]
    qty: Decimal
    ordered: bool


class FactIn(BaseModel):
    material_id: Id
    qty_fact: Optional[Decimal] = None


class FactsIn(BaseModel):
    facts: list[FactIn] = Field(min_length=1, max_length=2000)


class SurplusDecisionIn(BaseModel):
    material_id: Id
    decision: Literal["post", "ignore"]
    price: Optional[Decimal] = None


class InventoryPostIn(BaseModel):
    decisions: list[SurplusDecisionIn] = Field(default_factory=list, max_length=2000)
