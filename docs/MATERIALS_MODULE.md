# Модуль «Склад материалов» (v1) — удалён

> _Последнее редактирование: 2026-12-10_

Склад v1 (`/api/v2/materials`, `services/material_service/`, страница `/dashboard/materials`, действие
`materials.manage`, списание из бота) удалён в «Материалах v2», шаг 2.8a. Учёт материалов теперь ведёт
отдельный сервис — см. `docs/tech/ACCOUNTING.md`, план `docs/superpowers/plans/2026-12-09-materials-accounting-v2-plan.md`.

Что осталось до шага 2.8b (удаление таблиц, необратимо):

- Таблицы `materials`, `material_receipts`, `material_issues`, `material_issue_allocations` и модели
  `database/models/material.py`.
- Аналитика заявок берёт из них историю себестоимости материалов: `services/request_analytics/material_costs.py`.
- Запись `/api/v2/materials` в edge-allowlist обеих площадок — убрать при выкатке 2.8a.

«Закуп» менеджера в боте (`handlers/admin/materials.py`: «В работу» из «Закупа», правка запрошенных материалов)
к складу v1 не относится и остаётся. Прежнее описание модуля — в истории git.
