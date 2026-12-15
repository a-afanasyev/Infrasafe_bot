"""Справочник единиц измерения + фото позиции.

`units` заполняется единицами, которые уже есть у позиций (учётные и закупочные);
`materials.photo_media_id` — id фото в media-service.

Revision ID: accounting_0005
Revises: accounting_0004
"""
import sqlalchemy as sa
from alembic import op

revision = "accounting_0005"
down_revision = "accounting_0004"
branch_labels = None
depends_on = None

RUNTIME_ROLE = "accounting_app"


def upgrade():
    op.create_table(
        "units",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(length=30), nullable=False, unique=True),
        sa.Column("name_uz", sa.String(length=30), nullable=True),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
    )
    if op.get_bind().dialect.name == "postgresql":  # SELECT/INSERT — default privileges; правка — явно
        op.execute(f"GRANT UPDATE ON units TO {RUNTIME_ROLE}")
    op.execute("INSERT INTO units (name) SELECT unit FROM materials UNION SELECT purchase_unit FROM materials")
    with op.batch_alter_table("materials") as batch:
        batch.add_column(sa.Column("photo_media_id", sa.Integer(), nullable=True))


def downgrade():
    with op.batch_alter_table("materials") as batch:
        batch.drop_column("photo_media_id")
    op.drop_table("units")
