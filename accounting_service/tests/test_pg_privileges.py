"""Права рантайм-роли и триггер закрытого периода — на настоящем PostgreSQL.

Гоняется в CI-джобе accounting-migration-drift (после `alembic upgrade head`):
ACCOUNTING_PG_OWNER_URL — владелец, ACCOUNTING_PG_APP_URL — accounting_app.
Без переменных пропускается (локальный sqlite-прогон).
"""
import os
from datetime import date

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

OWNER_URL = os.getenv("ACCOUNTING_PG_OWNER_URL")
APP_URL = os.getenv("ACCOUNTING_PG_APP_URL")
pytestmark = pytest.mark.skipif(not (OWNER_URL and APP_URL), reason="нужен PostgreSQL CI-джобы")

# issues/issue_allocations удаляются суперадмином с 2026-12-12 (accounting_0003); журнал и
# записи идемпотентности — по-прежнему только дописываются.
APPEND_ONLY = ("audit_log", "issue_postings")
ADMIN_DELETABLE = ("issues", "issue_allocations", "receipt_docs", "batches", "materials", "material_categories",
                   "suppliers")


@pytest.fixture(scope="module")
def owner():
    engine = create_engine(OWNER_URL)
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def app_engine():
    engine = create_engine(APP_URL)
    yield engine
    engine.dispose()


@pytest.mark.parametrize("table", APPEND_ONLY)
@pytest.mark.parametrize("privilege", ["UPDATE", "DELETE", "TRUNCATE"])
def test_append_only_tables_are_append_only(app_engine, table, privilege):
    with app_engine.connect() as db:
        allowed = db.execute(text("SELECT has_table_privilege(current_user, :t, :p)"),
                             {"t": table, "p": privilege}).scalar()
    assert allowed is False


@pytest.mark.parametrize("table", ("issues", "issue_allocations"))
@pytest.mark.parametrize("privilege", ["UPDATE", "TRUNCATE"])
def test_issues_still_not_updatable(app_engine, table, privilege):
    """Удалить ошибочную выдачу суперадмин может, исправить на месте — нет (только сторно)."""
    with app_engine.connect() as db:
        allowed = db.execute(text("SELECT has_table_privilege(current_user, :t, :p)"),
                             {"t": table, "p": privilege}).scalar()
    assert allowed is False


@pytest.mark.parametrize("table", ADMIN_DELETABLE)
def test_admin_deletable_tables_allow_delete(app_engine, table):
    with app_engine.connect() as db:
        assert db.execute(text("SELECT has_table_privilege(current_user, :t, 'DELETE')"),
                          {"t": table}).scalar() is True, table


def test_runtime_role_has_no_ddl_and_no_alembic_version(app_engine):
    with app_engine.connect() as db:
        assert db.execute(text("SELECT has_table_privilege(current_user, 'alembic_version', 'INSERT')")).scalar() is False
        assert db.execute(text("SELECT has_schema_privilege(current_user, 'public', 'CREATE')")).scalar() is False
        assert db.execute(text("SELECT has_table_privilege(current_user, 'batches', 'UPDATE')")).scalar() is True
        # правка черновика закупки заменяет позиции (3.2)
        assert db.execute(text("SELECT has_table_privilege(current_user, 'purchase_lines', 'DELETE')")).scalar() is True
        # справочник единиц правится (переименование, скрытие) — accounting_0005
        assert db.execute(text("SELECT has_table_privilege(current_user, 'units', 'UPDATE')")).scalar() is True
        assert db.execute(text("SELECT has_table_privilege(current_user, 'units', 'INSERT')")).scalar() is True
        assert db.execute(text("SELECT has_sequence_privilege(current_user, 'units_id_seq', 'USAGE')")).scalar() is True


def test_closed_period_entries_cannot_be_written(owner, app_engine):
    with owner.begin() as db:
        db.execute(text("INSERT INTO periods (month, closed_at, closed_by, reopen_log) "
                        "VALUES ('2027-01-01', now(), 'test', '[]')"))
    try:
        entry = ("INSERT INTO ledger_entries (op_date, debit, credit, amount, source_type, source_id) "
                 "VALUES (:d, '2010', '1010', 10, 'issue', 1)")
        with pytest.raises(DBAPIError, match="period_closed"):
            with app_engine.begin() as db:
                db.execute(text(entry), {"d": date(2027, 1, 15)})
        with app_engine.begin() as db:
            entry_id = db.execute(text(entry + " RETURNING id"), {"d": date(2027, 2, 1)}).scalar()
        with pytest.raises(DBAPIError, match="period_closed"):
            with app_engine.begin() as db:
                db.execute(text("UPDATE ledger_entries SET op_date = '2027-01-31' WHERE id = :i"), {"i": entry_id})
        with app_engine.begin() as db:
            db.execute(text("DELETE FROM ledger_entries WHERE id = :i"), {"i": entry_id})
    finally:
        with owner.begin() as db:
            db.execute(text("DELETE FROM periods WHERE month = '2027-01-01'"))
