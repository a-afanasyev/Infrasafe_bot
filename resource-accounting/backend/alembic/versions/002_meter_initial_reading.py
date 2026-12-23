"""meters.initial_reading: показание прибора при постановке на учёт (A15-20)

Revision ID: 002
Revises: 001
"""
import sqlalchemy as sa

from alembic import op

revision = '002'
down_revision = '001'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('meters', sa.Column('initial_reading', sa.Numeric(18, 4), nullable=True))


def downgrade() -> None:
    op.drop_column('meters', 'initial_reading')
