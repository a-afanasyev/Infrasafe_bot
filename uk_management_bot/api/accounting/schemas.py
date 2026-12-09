"""Схемы ответов учёта материалов. Два набора: с ценами и без (R4).

Правило: модель с суффиксом `Public` — то, что можно отдать исполнителю и
жителю; денежных полей в ней нет. Исполнительские эндпоинты собирают ответ
ТОЛЬКО из `*Public`-моделей — `response_model` отрежет всё лишнее, даже если
сервис пришлёт цены. Гейт: tests/api/test_accounting_proxy.py.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Literal

from pydantic import BaseModel

#: Подстроки имён полей, по которым поле считается денежным.
MONEY_FIELD_MARKERS = ("price", "amount", "cost", "total", "sum")


class AccountingStatusOut(BaseModel):
    mode: Literal["prepare", "live"]
    service: Literal["ok", "unavailable"]


class MaterialPublic(BaseModel):
    """Позиция каталога для мастера: название, единица, свободный остаток."""

    id: int
    name: str
    unit: str
    is_integer: bool
    free_qty: Decimal
