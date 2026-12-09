"""Чистое FIFO-ядро склада v2: без I/O, только Decimal.

Отличия от ядра v1 (`uk_management_bot/services/material_service/_core.py`):
* порядок партий — `op_date, id`; расход на дату D берёт только партии с
  `op_date <= D` (design, развилка 2, правило B);
* себестоимость считается от остатка СУММЫ партии пропорционально количеству,
  последнее списание партии забирает весь остаток суммы — копейки не теряются;
* штучные материалы — только целые количества (L2).
"""
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

_MONEY = Decimal("0.01")
_QTY = Decimal("0.001")
_PRICE = Decimal("0.0001")
ZERO = Decimal("0")
# Потолки колонок Numeric(12,3) и Numeric(14,2): больше — 422, а не 500 от БД.
MAX_QTY = Decimal("999999999.999")
MAX_AMOUNT = Decimal("999999999999.99")


class CoreError(Exception):
    """База ошибок ядра."""


class ValidationError(CoreError):
    """Некорректные входные данные (→ 422)."""


class InsufficientStockError(CoreError):
    """Остатка на дату операции не хватает (→ 409)."""

    def __init__(self, available: Decimal):
        self.available = available
        super().__init__(f"недостаточно остатка: доступно {available}")


@dataclass(frozen=True)
class BatchView:
    """Снимок партии для аллокации."""

    id: int
    op_date: date
    qty_remaining: Decimal
    amount_remaining: Decimal


@dataclass(frozen=True)
class Allocation:
    """Списание из одной партии."""

    batch_id: int
    qty: Decimal
    amount: Decimal


def money(value: Decimal) -> Decimal:
    """Округлить сумму до 0.01 (ROUND_HALF_UP), как в v1."""
    return value.quantize(_MONEY, rounding=ROUND_HALF_UP)


def unit_price(total_amount: Decimal, qty: Decimal) -> Decimal:
    """Справочная цена за учётную единицу; в расчёте себестоимости не участвует."""
    return (total_amount / qty).quantize(_PRICE, rounding=ROUND_HALF_UP)


def parse_qty(value, *, is_integer: bool = False) -> Decimal:
    """Количество: Decimal > 0, шаг 0.001; для штучных — целое."""
    try:
        qty = Decimal(str(value))
        if not qty.is_finite() or qty <= 0:
            raise ValidationError("количество должно быть больше нуля")
        if qty > MAX_QTY:
            raise ValidationError("количество слишком большое")
        if qty != qty.quantize(_QTY):
            raise ValidationError("количество — не более 3 знаков после запятой")
    except (InvalidOperation, ValueError, TypeError):  # ValidationError сюда не попадает
        raise ValidationError("количество — не число") from None
    if is_integer and qty != qty.to_integral_value():
        raise ValidationError("штучный материал — только целое количество")
    return qty


def parse_amount(value) -> Decimal:
    """Сумма документа: Decimal >= 0, шаг 0.01."""
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or amount < 0:
            raise ValidationError("сумма не может быть отрицательной")
        if amount > MAX_AMOUNT:
            raise ValidationError("сумма слишком большая")
        if amount != amount.quantize(_MONEY):
            raise ValidationError("сумма — не более 2 знаков после запятой")
    except (InvalidOperation, ValueError, TypeError):  # ValidationError сюда не попадает
        raise ValidationError("сумма — не число") from None
    return amount


def to_stock_qty(purchase_qty: Decimal, factor: Decimal, *, is_integer: bool = False) -> Decimal:
    """Единицы закупки → учётные (L1): `qty × factor`, результат обязан быть
    допустимым учётным количеством (шаг 0.001, для штучных — целое)."""
    return parse_qty(purchase_qty * factor, is_integer=is_integer)


def allocate_fifo(batches: list[BatchView], qty: Decimal, op_date: date) -> list[Allocation]:
    """Разложить расход `qty` на дату `op_date` по партиям.

    `batches` — партии пары (склад, материал), отсортированные по `op_date, id`.
    Партии позже `op_date` не участвуют: на ту дату их ещё не было. Остаток —
    текущий, а не «на дату»: запоздалый расход берёт то, что осталось сейчас
    (design, развилка 2, правило B — история не пересчитывается).
    """
    remaining = qty
    available = ZERO
    allocations: list[Allocation] = []
    for batch in batches:
        if batch.op_date > op_date or batch.qty_remaining <= 0:
            continue
        available += batch.qty_remaining
        if remaining <= 0:
            continue
        take = min(batch.qty_remaining, remaining)
        amount = (batch.amount_remaining if take == batch.qty_remaining
                  else money(batch.amount_remaining * take / batch.qty_remaining))
        allocations.append(Allocation(batch_id=batch.id, qty=take, amount=amount))
        remaining -= take
    if remaining > 0:
        raise InsufficientStockError(available)
    return allocations


def total_cost(allocations: list[Allocation]) -> Decimal:
    return sum((a.amount for a in allocations), ZERO)
