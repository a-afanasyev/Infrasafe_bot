"""Причина закрытия «решено без выезда» (материалы v2, этап 0, решение И4).

Менеджер закрывает заявку, решённую по телефону, без фото и материалов;
причина — пометка для отчётов и аналитики. NULL — обычное выполнение.

Revision ID: 041
Revises: 040
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "041"
down_revision: Union[str, None] = "040"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("requests", sa.Column("no_visit_reason", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("requests", "no_visit_reason")
