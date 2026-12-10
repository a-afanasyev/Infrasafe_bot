# 📚 UK Management — документация

> _Последнее редактирование: 2026-12-05_

Индекс. Актуальность каждого документа — в **[DOCUMENTATION_STATUS.md](DOCUMENTATION_STATUS.md)**
(матрица 🟢/🟡/🔴/⚫).

**AUD5-PRAC-7 (2026-07-26):** документы, которые сам статус-отчёт помечал 🔴
(«вводит в заблуждение») и ⚫ («исторический архив»), физически убраны из корня
`docs/` в **[Archive/2026-07-26-stale-docs/](Archive/2026-07-26-stale-docs/README.md)** —
там же таблица «что именно устарело и куда смотреть вместо этого». Пометки в
матрице оказалось недостаточно: файл открывают по имени, а не через индекс.
**A9-P3-28 (2026-09-23):** вторая волна — исторические отчёты из корня `docs/`
уехали в **[Archive/2026-09-23-root-reports/](Archive/2026-09-23-root-reports/README.md)**,
аудиторские и security-отчёты (включая пентест из корня репо и бывший корневой
`audit/`) — в `audit/`.
Ниже — только то, на что можно опираться.

---

## Канонический комплект

**Продукт**
- [product/OVERVIEW.md](product/OVERVIEW.md) — продуктовое описание (роли, каналы, домены, границы)
- [product/PRD.md](product/PRD.md) — продуктовое ТЗ: персоны, сценарии, FR/NFR по модулям
- [product/BUSINESS_PROCESSES.md](product/BUSINESS_PROCESSES.md) — сквозные бизнес-процессы (онбординг, путь заявки, смены, группы)

**Технические документы** (`tech/`)
- [tech/ARCHITECTURE.md](tech/ARCHITECTURE.md) — архитектура, контейнеры, потоки данных, auth
- [tech/DATA_MODEL.md](tech/DATA_MODEL.md) — модель данных, ERD.
  ⚠️ Источник истины по схеме — `alembic/versions/` (baseline 001 + 002 и далее),
  а не какой-либо md-снимок: снимки протухают молча, миграции — нет
- [tech/API_REFERENCE.md](tech/API_REFERENCE.md) — `/api/v2/*`, RBAC-матрица, web-auth
- [tech/REQUESTS.md](tech/REQUESTS.md) — домен «Заявки» (статусы, назначение, приёмка)
- [tech/ANALYTICS.md](tech/ANALYTICS.md) — аналитика заявок: периоды и срезы, исполнители, CSV, нормативы, автоотчёт
- [tech/SHIFTS_AND_ASSIGNMENT.md](tech/SHIFTS_AND_ASSIGNMENT.md) — смены + движок назначения (5 классов)
- [tech/ROLES_AND_ACCESS.md](tech/ROLES_AND_ACCESS.md) — роли (RBAC), матрица доступа, `admin` vs `system_admin`
- [tech/RBAC.md](tech/RBAC.md) — права через действия каталога, админка «Роли и права», выкатка и откат
- [tech/AI_MANAGER.md](tech/AI_MANAGER.md) — ИИ-менеджер (DARK за `AI_MANAGER_ENABLED`)
- [tech/NEWS_WATCH.md](tech/NEWS_WATCH.md) — мониторинг отключений (DARK за `NEWS_WATCH_ENABLED`)
- [tech/NOTICES.md](tech/NOTICES.md) — раздел «Новости и уведомления», рассылка, отключения
- [tech/ARCHITECTURE_DIAGRAMS.md](tech/ARCHITECTURE_DIAGRAMS.md) — диаграммы (контейнеры, модули, ER)
- [tech/PAYMENT_CONTROL.md](tech/PAYMENT_CONTROL.md) — контроль платежей
- [tech/MEDIA_SERVICE.md](tech/MEDIA_SERVICE.md) — media-service: эндпоинты, потребители, ручной поиск фото через VPN
- [tech/openapi.json](tech/openapi.json) — снапшот OpenAPI `/api/v2/*`
- [tech/ACCOUNTING.md](tech/ACCOUNTING.md) — учёт материалов («Материалы v2»): `accounting_service/`, панель учёта, корзина мастера
- [MATERIALS_MODULE.md](MATERIALS_MODULE.md) — бывший «Склад материалов» v1 (FIFO): из кода удалён, таблицы живут до шага 2.8b
- [ELEVATORS_MODULE.md](ELEVATORS_MODULE.md) — модуль «Лифты»
- [CLEANING_MODULE.md](CLEANING_MODULE.md) — модуль «Уборка»: план, фото, нагрузка в этажах и м²
- [PASSPORT_MODULE.md](PASSPORT_MODULE.md) — модуль «Паспорт дома» (форма №3824); соответствие полей — [PASSPORT_FORM_MAPPING.md](PASSPORT_FORM_MAPPING.md)
- [ASSETS_MODULE.md](ASSETS_MODULE.md) — ТЗ модуля «Учёт ассетов» (не реализовано)
- [access-control/TECHNICAL_SPEC.md](access-control/TECHNICAL_SPEC.md) — контроль доступа (ANPR/пропуска)

**Инструкции для пользователей** — [manuals/](manuals/README.md): по каждой роли
DOCX для заказчика + текстовая часть в Markdown (житель, менеджер, исполнитель,
обходчик, охрана, администраторы, общая справка и FAQ).
- [guides/SHIFTS.md](guides/SHIFTS.md) — ревью смен с находками (на него ссылается код)
- Инструкции по модулям там же: уборка (менеджер, уборщица RU/UZ), паспорт дома (менеджер, инженер), листовка жителя и видеоинструкции (`manuals/poster/`, `manuals/video/`)

**Эксплуатация и разработка**
- [../README.md](../README.md) — быстрый старт, миграции (`migrate`), тесты (`make test-ci`)
- [ops/RUNBOOK.md](ops/RUNBOOK.md) — деплой, откат, порты, свежие грабли
- [ops/BACKUPS.md](ops/BACKUPS.md) — бэкапы БД
- [runbooks/outbox-failures.md](runbooks/outbox-failures.md) — разбор сбоев outbox
- [security/README.md](security/README.md) — политика безопасности и `security.txt`
- [integrations/UK-WEBHOOK-SENDER-SERVICE-TZ.md](integrations/UK-WEBHOOK-SENDER-SERVICE-TZ.md) — ТЗ вебхуков UK → InfraSafe
- [DOCKER_SETUP.md](DOCKER_SETUP.md) — compose-файлы и docker-окружение
- [LOCALIZATION_GUIDE.md](LOCALIZATION_GUIDE.md) — локализация (бот + фронт i18next)
- [DEPLOYMENT_CHECKLIST.md](DEPLOYMENT_CHECKLIST.md), [ROLLBACK.md](ROLLBACK.md) — чек-лист деплоя и откат
- [development/branch-policy.md](development/branch-policy.md) — жизненный цикл веток
- [development/known-constraints.md](development/known-constraints.md) — эксплуатационные ограничения
- [development/testing-conventions.md](development/testing-conventions.md) — соглашения по тестам

**Задачи и аудит**
- [audit/2026-05-20-backlog.md](audit/2026-05-20-backlog.md) — рабочий бэклог (источник истины по задачам)
- [audit/2026-05-20-backlog-manifest.md](audit/2026-05-20-backlog-manifest.md) — манифест: агрегаты и распределение по пакетам (генерируется)
- [audit/2026-06-12-closure-plan.md](audit/2026-06-12-closure-plan.md) — план закрытия по волнам
- `audit/` — также аудиторские и security-отчёты (исторические снимки, не норматив)
- `bugs-YYYY-MM-DD.md` — баг-репорты (конвенция из `CLAUDE.md`)


---

## Архив

- **[Archive/2026-07-26-stale-docs/](Archive/2026-07-26-stale-docs/README.md)** — 🔴/⚫ из корня `docs/`,
  перенесены 2026-07-26 (AUD5-PRAC-7). Есть таблица замен.
- **[Archive/2026-09-23-root-reports/](Archive/2026-09-23-root-reports/README.md)** — исторические
  отчёты и устаревшие справочники из корня `docs/` (A9-P3-28). Есть таблица замен.
- **Archive/Migration/**, **Archive/Phase_Reports/**, **Archive/Database/**,
  **Archive/Issues/**, **Archive/Old_Docs/** — более ранние волны архивации.

Правило: если документ противоречит коду — он либо правится, либо уезжает в
архив. Оставлять его в корне с пометкой «устарело» нельзя: пометку не читают.
