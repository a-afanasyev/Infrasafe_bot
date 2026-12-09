"""Роли учёта материалов: бухгалтер, кладовщик, директор («Материалы v2»).

``rbac_roles``: три системные роли-капабилити (режима меню бота у них нет,
работают в учётной панели). Права — действия ``accounting.*`` в
authz/catalog.py. Строки нужны, чтобы роли были видны в карточке сотрудника и
их права можно было менять в админке ролей (``rbac_role_permissions``
ссылается на ``rbac_roles.key``).

Revision ID: 042
Revises: 041
Create Date: 2026-12-10
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "042"
down_revision: Union[str, None] = "041"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

ROLES = (
    ("material_accountant", "Бухгалтер по материалам", "Учёт материалов: приход, списания, инвентаризация, закрытие месяца"),
    ("storekeeper", "Кладовщик", "Склад: приход, пересчёт при инвентаризации"),
    ("director", "Директор", "Учёт материалов: только просмотр склада и отчётов"),
)


def upgrade() -> None:
    # ON CONFLICT: суперадмин мог уже завести свою роль с таким ключом —
    # она становится системной (права и выданные роли сохраняются).
    for key, title, description in ROLES:
        op.execute(
            sa.text(
                "INSERT INTO rbac_roles (key, title, description, is_system) "
                "VALUES (:key, :title, :description, true) "
                "ON CONFLICT (key) DO UPDATE SET is_system = true"
            ).bindparams(key=key, title=title, description=description)
        )


def downgrade() -> None:
    # Переопределения прав ролей уходят каскадом (FK rbac_role_permissions).
    op.execute("DELETE FROM rbac_roles WHERE key IN ('material_accountant', 'storekeeper', 'director')")
