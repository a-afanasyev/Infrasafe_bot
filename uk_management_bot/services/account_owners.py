"""Владельцы лицевых счетов (выгрузка Mening Uyim) по квартирам.

Выгрузка — CSV ``Лицевой счёт;ФИО`` со значениями в кавычках. Каждая загрузка
заменяет таблицу ``account_owners`` целиком (снимок). Квартира связана со
счётом через ``apartments.account_number``; ФИО владельца — только информация
менеджеру, правила допуска (`services/residents/approval_rules.py`) её не видят.
"""
from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from typing import Iterable, Iterator, Literal

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from uk_management_bot.database.models import AccountOwner, AccountOwnerPhone, Apartment, AuditLog
from uk_management_bot.services.addresses.core import (
    _ACCOUNT_NUMBER_MAX_LEN,
    _ACCOUNT_NUMBER_RE,
)
from uk_management_bot.utils.person_name import normalize_full_name

MAX_BYTES = 5 * 1024 * 1024
MAX_ROWS = 20_000

_ACCOUNT_HEADERS = {"лицевой счёт", "лицевой счет", "л/с", "лс", "hisob raqami", "account", "account_number"}
_NAME_HEADERS = {"фио", "ф.и.о.", "ф.и.о", "f.i.sh", "f.i.sh.", "fish", "egasi", "владелец"}
_PHONE_HEADERS = {"phone", "телефон", "тел.", "тел", "telefon"}
_VALID_HEADERS = {"valid"}

OwnerCheckStatus = Literal["found", "no_account", "not_in_list"]


class OwnersFileError(ValueError):
    """Файл не похож на выгрузку владельцев — показывается менеджеру как есть."""


@dataclass(frozen=True)
class ImportSummary:
    total: int
    skipped: int
    linked: int


@dataclass(frozen=True)
class OwnerCheck:
    status: OwnerCheckStatus
    account_number: str | None = None
    owner_name: str | None = None
    # Номер жителя, если он совпал с телефоном владельца счёта; иначе None.
    phone_match: str | None = None


def _decode(raw: bytes) -> str:
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        # Excel на Windows сохраняет CSV в cp1251.
        return raw.decode("cp1251")


def _read_csv(raw: bytes) -> tuple[list[str], Iterator[list[str]]]:
    if len(raw) > MAX_BYTES:
        raise OwnersFileError("Файл больше 5 МБ")
    text = _decode(raw)
    delimiter = ";" if text.count(";") >= text.count(",") else ","
    rows = csv.reader(io.StringIO(text), delimiter=delimiter)
    return [cell.strip().lower() for cell in next(rows, [])], rows


def _column(header: list[str], names: set[str]) -> int | None:
    return next((i for i, h in enumerate(header) if h in names), None)


def is_phones_file(raw: bytes) -> bool:
    """Выгрузка телефонов: есть колонка телефона и нет колонки ФИО."""
    header, _ = _read_csv(raw)
    return _column(header, _PHONE_HEADERS) is not None and _column(header, _NAME_HEADERS) is None


def national_phone(value: str | None) -> str | None:
    """Номер Узбекистана → 9 цифр национальной части; иначе None.

    «+998 90 123-45-67», «998901234567» и «901234567» — один номер.
    """
    digits = "".join(ch for ch in value or "" if ch.isascii() and ch.isdigit())
    if len(digits) == 12 and digits.startswith("998"):
        return digits[3:]
    return digits if len(digits) == 9 else None


def _cell(row: list[str], col: int | None) -> str:
    return row[col].strip() if col is not None and len(row) > col else ""


def parse_phones_csv(raw: bytes) -> tuple[dict[str, set[str]], int]:
    """CSV ``account_number;phone[;valid]`` → ({счёт: {9 цифр}}, пропущено строк).

    Счёт может повторяться (несколько номеров); ``valid=0`` и номера не из 9/12
    цифр пропускаются.
    """
    header, rows = _read_csv(raw)
    acc_col = _column(header, _ACCOUNT_HEADERS)
    phone_col = _column(header, _PHONE_HEADERS)
    valid_col = _column(header, _VALID_HEADERS)
    if acc_col is None or phone_col is None:
        raise OwnersFileError("Нужны колонки «Лицевой счёт» и «Телефон»")

    phones: dict[str, set[str]] = {}
    skipped = 0
    for count, row in enumerate(rows, start=1):
        if count > MAX_ROWS:
            raise OwnersFileError(f"Больше {MAX_ROWS} строк")
        if not any(cell.strip() for cell in row):
            continue
        account = _cell(row, acc_col)
        phone = national_phone(_cell(row, phone_col))
        if (phone is None or _cell(row, valid_col) == "0"
                or len(account) > _ACCOUNT_NUMBER_MAX_LEN
                or not _ACCOUNT_NUMBER_RE.fullmatch(account)):
            skipped += 1
            continue
        phones.setdefault(account, set()).add(phone)
    if not phones:
        raise OwnersFileError("В файле нет ни одной строки с лицевым счётом и телефоном")
    return phones, skipped


def parse_owners_csv(raw: bytes) -> tuple[dict[str, str], int]:
    """CSV → ({счёт: ФИО}, число пропущенных строк). Дубль счёта — последний."""
    header, rows = _read_csv(raw)
    try:
        acc_col = next(i for i, h in enumerate(header) if h in _ACCOUNT_HEADERS)
        name_col = next(i for i, h in enumerate(header) if h in _NAME_HEADERS)
    except StopIteration:
        raise OwnersFileError("Нужны колонки «Лицевой счёт» и «ФИО»") from None

    owners: dict[str, str] = {}
    skipped = 0
    for count, row in enumerate(rows, start=1):
        if count > MAX_ROWS:
            raise OwnersFileError(f"Больше {MAX_ROWS} строк")
        if not any(cell.strip() for cell in row):
            continue
        account = row[acc_col].strip() if len(row) > acc_col else ""
        name = normalize_full_name(row[name_col]) if len(row) > name_col else ""
        if (not name or len(account) > _ACCOUNT_NUMBER_MAX_LEN
                or not _ACCOUNT_NUMBER_RE.fullmatch(account)):
            skipped += 1
            continue
        owners[account] = name[:255]
    if not owners:
        raise OwnersFileError("В файле нет ни одной строки с лицевым счётом и ФИО")
    return owners, skipped


async def replace_owners(
    db: AsyncSession, owners: dict[str, str], skipped: int, actor_id: int,
) -> ImportSummary:
    """Заменить снимок владельцев одной транзакцией."""
    await db.execute(delete(AccountOwner))
    db.add_all(
        AccountOwner(account_number=acc, owner_name=name, imported_by=actor_id)
        for acc, name in owners.items()
    )
    linked = await _count_linked(db, owners.keys())
    # ФИО в аудит не пишем — только объём.
    db.add(AuditLog(
        action="account_owners_imported",
        user_id=actor_id,
        details={"total": len(owners), "skipped": skipped, "linked": linked},
    ))
    await db.commit()
    return ImportSummary(total=len(owners), skipped=skipped, linked=linked)


async def replace_phones(
    db: AsyncSession, phones: dict[str, set[str]], skipped: int, actor_id: int,
) -> ImportSummary:
    """Заменить снимок телефонов одной транзакцией; ФИО не трогаются."""
    await db.execute(delete(AccountOwnerPhone))
    db.add_all(
        AccountOwnerPhone(account_number=acc, phone=phone, imported_by=actor_id)
        for acc, numbers in phones.items() for phone in numbers
    )
    linked = await _count_linked(db, phones.keys())
    # Номера в аудит не пишем — только объём.
    db.add(AuditLog(
        action="account_owner_phones_imported",
        user_id=actor_id,
        details={"total": len(phones), "skipped": skipped, "linked": linked},
    ))
    await db.commit()
    return ImportSummary(total=len(phones), skipped=skipped, linked=linked)


async def _count_linked(db: AsyncSession, accounts: Iterable[str]) -> int:
    accounts = list(accounts)
    linked = 0
    # IN-список кусками: на 20 000 счетов не упираемся в лимит параметров.
    for start in range(0, len(accounts), 1000):
        chunk = accounts[start:start + 1000]
        linked += (await db.execute(
            select(func.count()).select_from(Apartment).where(Apartment.account_number.in_(chunk))
        )).scalar_one()
    return linked


async def owners_summary(db: AsyncSession) -> dict:
    """Сколько владельцев и телефонов загружено, когда, и сколько нашли свою квартиру."""
    total, imported_at = (await db.execute(
        select(func.count(), func.max(AccountOwner.imported_at))
    )).one()
    linked = (await db.execute(
        select(func.count()).select_from(AccountOwner)
        .join(Apartment, Apartment.account_number == AccountOwner.account_number)
    )).scalar_one()
    phone_accounts = select(AccountOwnerPhone.account_number).distinct().subquery()
    phones_total = (await db.execute(select(func.count()).select_from(phone_accounts))).scalar_one()
    phones_linked = (await db.execute(
        select(func.count()).select_from(phone_accounts)
        .join(Apartment, Apartment.account_number == phone_accounts.c.account_number)
    )).scalar_one()
    return {"total": total, "linked": linked, "imported_at": imported_at,
            "phones_total": phones_total, "phones_linked": phones_linked}


# (лицевой счёт, ФИО владельца, телефоны владельца — 9 цифр)
OwnerInfo = tuple[str | None, str | None, frozenset[str]]


async def owner_lookup(db: AsyncSession, apartment_ids: Iterable[int]) -> dict[int, OwnerInfo]:
    """{apartment_id: (account_number, owner_name, phones)} двумя запросами."""
    ids = set(apartment_ids)
    if not ids:
        return {}
    rows = (await db.execute(
        select(Apartment.id, Apartment.account_number, AccountOwner.owner_name)
        .outerjoin(AccountOwner, AccountOwner.account_number == Apartment.account_number)
        .where(Apartment.id.in_(ids))
    )).all()
    accounts = {account for _, account, _ in rows if account}
    phones: dict[str, set[str]] = {}
    if accounts:
        for account, phone in (await db.execute(
            select(AccountOwnerPhone.account_number, AccountOwnerPhone.phone)
            .where(AccountOwnerPhone.account_number.in_(accounts))
        )).all():
            phones.setdefault(account, set()).add(phone)
    return {apt_id: (account, owner, frozenset(phones.get(account, ())))
            for apt_id, account, owner in rows}


def owner_check(found: OwnerInfo | None, user_phone: str | None = None) -> OwnerCheck:
    """Кто владелец лицевого счёта квартиры по Mening Uyim; совпал ли его номер с номером жителя."""
    account, owner, phones = found or (None, None, frozenset())
    if not account:
        return OwnerCheck(status="no_account")
    phone_match = user_phone if national_phone(user_phone) in phones else None
    if not owner:
        return OwnerCheck(status="not_in_list", account_number=account, phone_match=phone_match)
    return OwnerCheck(status="found", account_number=account, owner_name=owner, phone_match=phone_match)
