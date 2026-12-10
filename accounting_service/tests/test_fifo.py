import random
from datetime import date
from decimal import Decimal as D

import pytest

from accounting_service.core.fifo import (
    BatchView, InsufficientStockError, ValidationError, allocate_fifo, money, parse_amount,
    parse_qty, to_stock_qty, total_cost, unit_price,
)

D1, D2, D3 = date(2027, 1, 10), date(2027, 1, 20), date(2027, 2, 1)


def batch(id, op_date, qty, amount):
    return BatchView(id=id, op_date=op_date, qty_remaining=D(qty), amount_remaining=D(amount))


def test_fifo_takes_oldest_first_and_splits_across_batches():
    result = allocate_fifo([batch(1, D1, "2", "200"), batch(2, D2, "5", "600")], D("3"), D3)
    assert [(a.batch_id, a.qty, a.amount) for a in result] == [(1, D("2"), D("200")), (2, D("1"), D("120.00"))]
    assert total_cost(result) == D("320.00")


def test_backdated_issue_ignores_batches_received_later():
    """Правило B: расход на дату D не берёт партию, которой тогда ещё не было."""
    batches = [batch(1, D1, "1", "100"), batch(2, D3, "10", "1000")]
    with pytest.raises(InsufficientStockError) as exc:
        allocate_fifo(batches, D("2"), D2)
    assert exc.value.available == D("1")
    assert [a.batch_id for a in allocate_fifo(batches, D("1"), D2)] == [1]


def test_insufficient_stock_reports_available_and_skips_empty():
    with pytest.raises(InsufficientStockError) as exc:
        allocate_fifo([batch(1, D1, "0", "0"), batch(2, D1, "1.5", "30")], D("2"), D3)
    assert exc.value.available == D("1.5")


def test_last_withdrawal_takes_remaining_kopecks():
    """3 единицы за 100.00: 33.33 + 33.34 (половина остатка 66.67) + остаток 33.33."""
    qty, amount, taken = D("3"), D("100.00"), []
    for _ in range(3):
        (a,) = allocate_fifo([batch(1, D1, qty, amount)], D("1"), D3)
        taken.append(a.amount)
        qty, amount = qty - a.qty, amount - a.amount
    assert taken == [D("33.33"), D("33.34"), D("33.33")]
    assert (qty, amount) == (D("0"), D("0.00"))


def test_property_no_kopeck_and_no_quantity_is_lost():
    """Инвариант остатка: при любых списаниях сумма аллокаций + остаток = приход."""
    rng = random.Random(20261209)
    for _ in range(300):
        batches = [batch(i, D1, D(rng.randint(1, 5000)) / 1000, D(rng.randint(0, 500000)) / 100)
                   for i in range(1, rng.randint(2, 5))]
        qty_in = sum(b.qty_remaining for b in batches)
        amount_in = sum(b.amount_remaining for b in batches)
        qty_out = amount_out = D("0")
        while True:
            want = D(rng.randint(1, 3000)) / 1000
            try:
                allocations = allocate_fifo(batches, want, D3)
            except InsufficientStockError as exc:
                if exc.available == 0:
                    break
                allocations = allocate_fifo(batches, exc.available, D3)
            by_id = {a.batch_id: a for a in allocations}
            batches = [
                BatchView(b.id, b.op_date, b.qty_remaining - by_id[b.id].qty,
                          b.amount_remaining - by_id[b.id].amount) if b.id in by_id else b
                for b in batches
            ]
            assert all(b.qty_remaining >= 0 and b.amount_remaining >= 0 for b in batches)
            qty_out += sum(a.qty for a in allocations)
            amount_out += total_cost(allocations)
        assert (qty_out, amount_out) == (qty_in, amount_in)
        assert all(b.amount_remaining == 0 for b in batches)


@pytest.mark.parametrize("value", ["abc", "0", "-1", "1.2345", None, "NaN", "Infinity"])
def test_parse_qty_rejects_bad_values(value):
    with pytest.raises(ValidationError):
        parse_qty(value)


def test_integer_materials_accept_only_whole_quantities():
    assert parse_qty("2", is_integer=True) == D("2")
    assert parse_qty("2.000", is_integer=True) == D("2")
    with pytest.raises(ValidationError):
        parse_qty("2.5", is_integer=True)


def test_purchase_units_convert_to_stock_units():
    assert to_stock_qty(D("2"), D("50")) == D("100")          # 2 бухты по 50 м
    assert to_stock_qty(D("1.5"), D("0.25")) == D("0.375")
    with pytest.raises(ValidationError):
        to_stock_qty(D("1"), D("0.3333"))                     # мельче шага учёта
    with pytest.raises(ValidationError):
        to_stock_qty(D("0.5"), D("3"), is_integer=True)       # полторы штуки


def test_amount_and_price_helpers():
    assert parse_amount("120.50") == D("120.50")
    for bad in ("-1", "1.005", "x", "NaN"):
        with pytest.raises(ValidationError):
            parse_amount(bad)
    assert money(D("0.125")) == D("0.13")
    assert unit_price(D("100"), D("3")) == D("33.3333")


@pytest.mark.parametrize("value", ["1e30", "1000000000", "1e-30"])
def test_out_of_range_qty_is_validation_error(value):
    with pytest.raises(ValidationError):
        parse_qty(value)


def test_out_of_range_amount_is_validation_error():
    with pytest.raises(ValidationError):
        parse_amount("1e15")
