"""«Материалы v2», PR 1.3: у пользователя только с веб-ролью (бухгалтер,
кладовщик, директор) нет режима меню бота — главное меню обязано собраться
без падения и без чужих разделов."""
import pytest

from uk_management_bot.keyboards.base import get_main_keyboard_for_role, get_role_switch_inline


@pytest.mark.parametrize("role", ["material_accountant", "storekeeper", "director"])
def test_main_menu_builds_for_web_only_role(role):
    keyboard = get_main_keyboard_for_role(role, [role], user_status="approved")
    texts = [button.text for row in keyboard.keyboard for button in row]
    assert texts, "меню не должно быть пустым"
    assert not any("Админ" in text or "Смен" in text for text in texts), texts
    assert get_role_switch_inline([role], role).inline_keyboard == []
