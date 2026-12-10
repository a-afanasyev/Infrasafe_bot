"""Материалы заявки и протокол проведения («Материалы v2», PR 2.3, design 3.1/2.1).

``request_material_lines`` — черновик расхода мастера и след проведения;
``material_postings`` — состояние проведения списания в БД ядра;
``requests.cost_bearer`` — за чей счёт материалы (Р46), по умолчанию УК.

Revision ID: 043
Revises: 042
Create Date: 2026-12-10
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "043"
down_revision: Union[str, None] = "042"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "request_material_lines",
        sa.Column("line_id", sa.String(length=36), primary_key=True),
        sa.Column("request_number", sa.String(length=20), nullable=False),
        sa.Column("kind", sa.String(length=10), nullable=False),
        sa.Column("material_id", sa.Integer(), nullable=True),
        sa.Column("material_name", sa.String(length=300), nullable=False),
        sa.Column("unit", sa.String(length=30), nullable=True),
        sa.Column("qty", sa.Numeric(12, 3), nullable=False),
        sa.Column("state", sa.String(length=20), nullable=False),
        sa.Column("posting_id", sa.String(length=36), nullable=True),
        sa.Column("issue_id", sa.Integer(), nullable=True),
        sa.Column("photo_media_id", sa.Integer(), nullable=True),
        sa.Column("added_by", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("posted_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("qty > 0", name="ck_request_material_lines_qty_positive"),
    )
    op.create_index("ix_request_material_lines_request_state", "request_material_lines",
                    ["request_number", "state"])
    op.create_index("ix_request_material_lines_material_state", "request_material_lines",
                    ["material_id", "state"])
    op.create_table(
        "material_postings",
        sa.Column("posting_id", sa.String(length=36), primary_key=True),
        sa.Column("request_number", sa.String(length=20), nullable=False),
        sa.Column("state", sa.String(length=20), nullable=False),
        sa.Column("op_date", sa.Date(), nullable=False),
        sa.Column("lines", sa.JSON(), nullable=False),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.Column("lines_hash", sa.String(length=64), nullable=False),
        sa.Column("result", sa.JSON(), nullable=True),
        sa.Column("actor_id", sa.Integer(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("posted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("applied_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_material_postings_request_state", "material_postings", ["request_number", "state"])
    op.add_column("requests", sa.Column("cost_bearer", sa.String(length=30), nullable=False,
                                        server_default="uk"))


def downgrade() -> None:
    op.drop_column("requests", "cost_bearer")
    op.drop_index("ix_material_postings_request_state", table_name="material_postings")
    op.drop_table("material_postings")
    op.drop_index("ix_request_material_lines_material_state", table_name="request_material_lines")
    op.drop_index("ix_request_material_lines_request_state", table_name="request_material_lines")
    op.drop_table("request_material_lines")
