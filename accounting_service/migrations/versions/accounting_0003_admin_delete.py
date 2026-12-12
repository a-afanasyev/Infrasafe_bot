"""Удаление ошибочных записей суперадмином (решение владельца 2026-12-12): рантайм-роли — DELETE
на документы, их партии/распределения и справочники.

Учёт по-прежнему append-only для журнала (`audit_log`) и записей идемпотентности
(`issue_postings`): их рантайм-роль не удаляет. Закрытый месяц защищает триггер
`ledger_closed_period_guard`, а сервис удаляет только в открытом месяце.

Revision ID: accounting_0003
Revises: accounting_0002
"""
from alembic import op

revision = "accounting_0003"
down_revision = "accounting_0002"
branch_labels = None
depends_on = None

RUNTIME_ROLE = "accounting_app"
TABLES = ("issues", "issue_allocations", "receipt_docs", "batches", "materials", "material_categories", "suppliers")


def upgrade():
    if op.get_bind().dialect.name == "postgresql":
        for table in TABLES:
            op.execute(f"GRANT DELETE ON {table} TO {RUNTIME_ROLE}")


def downgrade():
    if op.get_bind().dialect.name == "postgresql":
        for table in TABLES:
            op.execute(f"REVOKE DELETE ON {table} FROM {RUNTIME_ROLE}")
