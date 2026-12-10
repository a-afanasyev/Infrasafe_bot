"""Правка черновика закупки (3.2) заменяет его позиции: рантайм-роли — DELETE на purchase_lines."""
from alembic import op

revision = 'accounting_0002'
down_revision = 'accounting_0001'
branch_labels = None
depends_on = None

RUNTIME_ROLE = "accounting_app"


def upgrade():
    if op.get_bind().dialect.name == "postgresql":
        op.execute(f"GRANT DELETE ON purchase_lines TO {RUNTIME_ROLE}")


def downgrade():
    if op.get_bind().dialect.name == "postgresql":
        op.execute(f"REVOKE DELETE ON purchase_lines FROM {RUNTIME_ROLE}")
