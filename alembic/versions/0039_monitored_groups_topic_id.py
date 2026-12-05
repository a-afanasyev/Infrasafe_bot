"""Group Intake: привязка приёма заявок к одной теме группы-форума.

Решение владельца 2026-12-04: в группе с темами («ЗАЯВКИ Диспетчеру»,
«Охрана», «Реклама»…) бот принимает заявки только из одной темы; остальные
темы не читаются вовсе — ни БД-гейтов, ни LLM. ``topic_id`` =
``message_thread_id`` темы; NULL — прежнее поведение (все сообщения группы).

Revision ID: 039
Revises: 038
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "039"
down_revision: Union[str, None] = "038"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "monitored_groups", sa.Column("topic_id", sa.Integer(), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("monitored_groups", "topic_id")
