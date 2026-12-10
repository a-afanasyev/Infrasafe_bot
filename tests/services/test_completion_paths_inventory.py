"""PR 0.2: перечень путей, закрывающих заявку в «Выполнена».

Правило фото (N2) живёт в каноне, а факты о фото собирает раннер. Новый путь
закрытия обязан идти через тот же конвейер: `run_command_async` (факты
собираются сами) либо `run_command_sync(..., photos=...)`. Этот гейт падает,
когда команда завершения появляется в новом файле: добавьте файл сюда,
убедившись, что путь передаёт факты о фото.

Прямую запись `status = "Выполнена"` мимо канона ловит
`test_workflow_inventory.py`; забытый `photos=` в sync-пути — сам раннер
(`PhotoFactsUnavailable`, fail-closed).
"""
import re
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parents[2] / "uk_management_bot"
_COMPLETE = re.compile(r"Action\.(EXECUTOR_COMPLETE|MANAGER_COMPLETE)\b")

# Файл → как путь получает факты о фото.
EXPECTED = {
    # PATCH статуса (api/requests/router.py) команду не называет: статус →
    # команда выводит канон (LegacyStatusIntent), исполняет run_command_async.
    "services/executor_completion.py": "«Готово» (API и бот-фото) → preflight + run_command_async",
    "services/request_materials/awaiting.py": "«ждёт склад»: «Готово» после инвентаризации → run_command_async",
    "handlers/requests/executor.py": "бот исполнителя → _photo_facts_or_error + sync(photos=)",
    "handlers/admin/actions.py": "бот менеджера → photo_facts_for + sync(photos=)",
    "keyboards/admin.py": "кнопка mgr_complete_ → handlers/admin/actions.py",
    "services/photo_rules.py": "сам список завершающих команд",
    # Не исполняют команду — только читают её имя:
    "services/workflow_notifications.py": "тексты уведомлений",
    "services/ai_manager/public_status.py": "публичный статус",
}


def test_completion_commands_only_in_known_files():
    found = set()
    for path in PACKAGE_ROOT.rglob("*.py"):
        rel = path.relative_to(PACKAGE_ROOT).as_posix()
        if "tests/" in rel or rel.startswith("utils/request_workflow/"):
            continue
        if _COMPLETE.search(path.read_text(encoding="utf-8")):
            found.add(rel)
    assert found == set(EXPECTED), (
        f"новые: {sorted(found - set(EXPECTED))}, исчезли: {sorted(set(EXPECTED) - found)}"
    )


def test_sync_completion_callers_pass_photo_facts():
    for rel in ("handlers/requests/executor.py", "handlers/admin/actions.py"):
        assert "photos=" in (PACKAGE_ROOT / rel).read_text(encoding="utf-8"), rel
