"""Телефоны владельцев лицевых счетов из выгрузки Mening Uyim: ``account_owner_phones``.

Снимок последней загрузки (без истории), отдельный от ``account_owners``: ФИО и
телефоны приходят разными файлами. Номер — национальная часть, 9 цифр; по нему
менеджер видит, что номер Telegram жителя совпадает с номером владельца счёта.
Гранты рантайм-ролям даёт ALTER DEFAULT PRIVILEGES роли миграций (как в 030).

Revision ID: 041
Revises: 040
Create Date: 2026-12-09
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "041"
down_revision: Union[str, None] = "040"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "account_owner_phones",
        sa.Column("account_number", sa.String(64), primary_key=True),
        sa.Column("phone", sa.String(9), primary_key=True),
        sa.Column("imported_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
        sa.Column("imported_by", sa.Integer(),
                  sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("account_owner_phones")
