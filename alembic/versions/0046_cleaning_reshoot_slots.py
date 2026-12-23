"""Уборка: точки к пересъёмке после «Вернуть на досъёмку» (A15-15).

Без них прежние кадры оставались текущими, и первый же новый завершал задание.
NULL — задание не возвращали; старый код колонку не читает.

Revision ID: 046
Revises: 045
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "046"
down_revision: Union[str, None] = "045"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("cleaning_tasks", sa.Column(
        "reshoot_slots", sa.JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=True))


def downgrade() -> None:
    op.drop_column("cleaning_tasks", "reshoot_slots")
