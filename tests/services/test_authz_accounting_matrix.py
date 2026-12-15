"""«Материалы v2», PR 1.3: роли и действия учёта (design, раздел 6).

Полный состав ролей каждого действия держит снимок прав; здесь — смысловые
инварианты матрицы, которые не должны сломаться при правке каталога.
"""
import json
from types import SimpleNamespace

import pytest

from uk_management_bot.api.rbac.service import apply_user_roles
from uk_management_bot.authz import ACTIONS, actions_for_roles, can
from uk_management_bot.authz.catalog import KNOWN_ROLES, is_menu_mode

ACCOUNTING = {key for key in ACTIONS if key.startswith("accounting.")}
WEB_ONLY_ROLES = ("material_accountant", "storekeeper", "director")


def _user(roles, status="approved"):
    return SimpleNamespace(roles=json.dumps(roles), status=status, telegram_id=1)


def test_executor_gets_no_accounting_action():
    """R4: мастеру цены не отдаются — ни одно действие учёта ему не выдано."""
    assert not actions_for_roles({"executor"}) & ACCOUNTING
    assert "requests.materials.own" in actions_for_roles({"executor"})


@pytest.mark.parametrize("role,expected", [
    ("director", {"accounting.panel", "accounting.stock.read", "accounting.reports.read"}),
    # accounting.materials.photo — решение владельца 2026-12-15: фото позиции грузит и кладовщик
    ("storekeeper", {"accounting.panel", "accounting.stock.read", "accounting.receipts.post",
                     "accounting.inventory.manage", "accounting.materials.photo"}),
])
def test_narrow_roles_get_exactly_their_actions(role, expected):
    assert actions_for_roles({role}) == expected


def test_accountant_and_engineer_follow_the_matrix():
    accountant = actions_for_roles({"material_accountant"})
    # accounting.records.delete — по умолчанию ни одной роли, только суперадмин (решение 2026-12-12)
    assert accountant == (ACCOUNTING - {"accounting.purchases.manage", "accounting.purchases.approve",
                                        "accounting.inventory.unlock", "accounting.records.delete"}) | {
        "payments.read", "addresses.read", "addresses.apartments.read"}
    engineer = actions_for_roles({"engineer"})
    assert "dashboard.use" in engineer, "И1: инженер сохраняет дашборд"
    assert engineer & ACCOUNTING == ACCOUNTING - {
        "accounting.purchases.approve", "accounting.issues.backdate", "accounting.issues.reverse",
        "accounting.inventory.manage", "accounting.inventory.post", "accounting.inventory.unlock",
        "accounting.periods.close", "accounting.records.delete", "accounting.receipts.redate"}


@pytest.mark.parametrize("role", WEB_ONLY_ROLES)
def test_web_only_role_is_capability_without_dashboard(role):
    """Бухгалтер, кладовщик и директор — не режим меню бота и не основной дашборд."""
    assert role in KNOWN_ROLES and not is_menu_mode(role)
    assert "dashboard.use" not in actions_for_roles({role})
    user = SimpleNamespace(roles="[]", active_role=None)
    # Единственная роль — веб-роль: запись ролей не падает, режим = сама роль.
    assert apply_user_roles(user, [role]) == role
    assert can(_user([role]), "accounting.panel")
    assert not can(_user([role], status="pending"), "accounting.panel")
