"""Артикулы позиций (решение владельца 2026-12-12): префикс категории + номер.

У категории — `prefix` (пусто = «K<id>») и счётчик `sku_seq`; артикул материала
`<префикс>-0001` выдаёт сервис при создании, он уникален. Существующим позициям
без артикула номера раздаются здесь, по категориям в порядке id.

Revision ID: accounting_0004
Revises: accounting_0003
"""
import sqlalchemy as sa
from alembic import op

revision = "accounting_0004"
down_revision = "accounting_0003"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("material_categories") as batch:
        batch.add_column(sa.Column("prefix", sa.String(length=10), nullable=True))
        batch.add_column(sa.Column("sku_seq", sa.Integer(), server_default="0", nullable=False))
        batch.create_unique_constraint("uq_material_categories_prefix", ["prefix"])
    conn = op.get_bind()
    taken = {sku for (sku,) in conn.execute(sa.text("SELECT sku FROM materials WHERE sku IS NOT NULL AND sku <> ''"))}
    seq: dict[int, int] = {}
    rows = conn.execute(sa.text(
        "SELECT id, category_id FROM materials WHERE sku IS NULL OR sku = '' ORDER BY category_id, id")).all()
    for material_id, category_id in rows:
        while True:
            seq[category_id] = seq.get(category_id, 0) + 1
            sku = f"K{category_id}-{seq[category_id]:04d}"
            if sku not in taken:
                break
        taken.add(sku)
        conn.execute(sa.text("UPDATE materials SET sku = :sku WHERE id = :id"), {"sku": sku, "id": material_id})
    for category_id, last in seq.items():
        conn.execute(sa.text("UPDATE material_categories SET sku_seq = :n WHERE id = :id"),
                     {"n": last, "id": category_id})
    with op.batch_alter_table("materials") as batch:
        batch.create_unique_constraint("uq_materials_sku", ["sku"])


def downgrade():
    with op.batch_alter_table("materials") as batch:
        batch.drop_constraint("uq_materials_sku", type_="unique")
    with op.batch_alter_table("material_categories") as batch:
        batch.drop_constraint("uq_material_categories_prefix", type_="unique")
        batch.drop_column("sku_seq")
        batch.drop_column("prefix")
