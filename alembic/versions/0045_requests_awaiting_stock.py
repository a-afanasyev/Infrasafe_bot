"""«Ждёт склад» (материалы v2, этап 3.3, решение И5).

Мастер нажал «Готово», пока на складе инвентаризация: фото сохранены, заявка
остаётся «В работе» с моментом нажатия и закрывается сама после снятия
блокировки. NULL — заявка склад не ждёт; `awaiting_stock_by` — нажавший
исполнитель (закрывает только он).

Revision ID: 045
Revises: 044
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "045"
down_revision: Union[str, None] = "044"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("requests", sa.Column("awaiting_stock_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("requests", sa.Column("awaiting_stock_by", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("requests", "awaiting_stock_by")
    op.drop_column("requests", "awaiting_stock_at")
