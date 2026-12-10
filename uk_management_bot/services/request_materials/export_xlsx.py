"""XLSX выгрузки в «PROFK Учёт» и реестра приходов для сверки с ЭСФ (4.3).

Числа и даты — значениями Excel, текст из справочников и документов — строго
текстом: строка с «=» иначе станет формулой (AUD7-SEC-04).
"""
from __future__ import annotations

import io
from datetime import date
from decimal import Decimal

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

MONEY = "#,##0.00"
DATE = "DD.MM.YYYY"

ENTRY_COLUMNS = (
    ("Дата", "op_date", DATE), ("Дт", "debit", None), ("Кт", "credit", None), ("Сумма", "amount", MONEY),
    ("Материал", "material", None), ("Поставщик", "supplier", None), ("ИНН", "supplier_inn", None),
    ("Заявка", "request_number", None), ("Дом", "building", None), ("Двор", "yard", None),
    ("Основание", "source_type", None), ("№ основания", "source_id", None), ("№ проводки", "id", None),
    ("Сторно проводки №", "reversal_of", None),
)
RECEIPT_COLUMNS = (
    ("Дата", "doc_date", DATE), ("Номер документа", "doc_number", None), ("Поставщик", "supplier", None),
    ("ИНН", "supplier_inn", None), ("Сумма", "amount", MONEY), ("№ прихода", "doc_id", None),
    ("Сторно прихода №", "reversal_of_doc_id", None),
)


def _value(raw, fmt):
    if raw is None:
        return None
    if fmt == MONEY:
        return Decimal(str(raw))
    if fmt == DATE:
        return date.fromisoformat(str(raw)[:10])
    if isinstance(raw, int):
        return raw
    return ILLEGAL_CHARACTERS_RE.sub("", str(raw))


def _sheet(ws: Worksheet, title: str, columns, rows: list[dict]) -> None:
    ws.append([title])
    ws["A1"].font = Font(bold=True)
    ws.append([name for name, _, _ in columns])
    for cell in ws[2]:
        cell.font = Font(bold=True)
    for row in rows:
        ws.append([_value(row.get(key), fmt) for _, key, fmt in columns])
        for cell, (_, _, fmt) in zip(ws[ws.max_row], columns):
            if cell.data_type == "f":  # текст с «=» — не формула
                cell.data_type = "s"
            if fmt:
                cell.number_format = fmt
    for index, (name, _, _) in enumerate(columns, start=1):
        ws.column_dimensions[get_column_letter(index)].width = max(12, len(name) + 2)


def _bytes(wb: Workbook) -> bytes:
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def export_xlsx(data: dict) -> bytes:
    month = date.fromisoformat(str(data["month"])[:10])
    wb = Workbook()
    _sheet(wb.active, f"Выгрузка склада за {month:%m.%Y}, версия {data['version']}", ENTRY_COLUMNS, data["entries"])
    wb.active.title = "Проводки"
    _sheet(wb.create_sheet("Приходы (ЭСФ)"), f"Приходы за {month:%m.%Y}", RECEIPT_COLUMNS, data["receipts"])
    return _bytes(wb)


def receipts_xlsx(rows: list[dict], date_from: date, date_to: date) -> bytes:
    wb = Workbook()
    wb.active.title = "Приходы (ЭСФ)"
    _sheet(wb.active, f"Приходы с {date_from:%d.%m.%Y} по {date_to:%d.%m.%Y}", RECEIPT_COLUMNS, rows)
    return _bytes(wb)
