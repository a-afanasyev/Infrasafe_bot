# Статус документации проекта UK Management

> _Последнее редактирование: 2026-12-05_

> **Сверка 2026-12-05 (изменения 2026-11-22…12-03):** догнали код правки
> безопасности аудитов #12–#14 и последние фиксы — `tech/API_REFERENCE.md`
> (колл-центр по внутреннему id и номеру звонящего, `approve` сотрудника из
> «отклонён», единый 403 по чужой заявке, 422 на мусорный ввод, отзыв сессий
> при смене пароля, TTL refresh 7 д, §2.21 — ссылки на документы модулей),
> `tech/ARCHITECTURE.md` и `tech/DATA_MODEL.md` (сессии, проверка данных входа
> Telegram, head 038 с таблицей миграций 019–038), `tech/REQUESTS.md` (уровень
> адреса `parking`, отказ по чужой заявке), `tech/RBAC.md` (фоновое обновление
> прав вкладки), `PASSPORT_MODULE.md` и `CLAUDE.md` (модуль
> включён на обеих площадках), индекс `README.md` (+RBAC, AI_MANAGER,
> NEWS_WATCH, NOTICES, CLEANING, PASSPORT, manuals, BACKUPS).
> **Инструкции пользователей (`manuals/`) сверены 2026-12-05:** менеджер — 9 новых
> глав (ИИ-разбор, диспетчер, отклонённые и удалённые сотрудники, новости и
> уведомления, отключения, календарь и каналы, уборка, паспорта домов, страница
> жителей) и правки 14 глав; житель RU/UZ (обязательные телефон и документ,
> согласие на ПДн, паркинг, заявки по квартире, фото «до работ», новости и
> уборка); исполнитель RU/UZ (отключение воды сантехником, уборка, диспетчер);
> администратор (роль «Диспетчер», приглашения из веба, специализации,
> удалённые); общая справка; уборка (площади и м², пожарная лестница, −1 этаж).
> DOCX из `.md` и PDF по уборке пересобраны. **DOCX менеджера — от 2026-10-31,
> отстаёт от `02-manager.md`** (нужны снимки с боевого кабинета).
> **Не сделано, осталось 🟡:** диаграммы `DATA_MODEL.md` (таблицы модулей после
> 028) и колонка RBAC в `API_REFERENCE.md` §2–§3 (старые `require_roles` вместо
> действий каталога — пересборка перечня от 2026-10-31 в ветку не вошла).

> **2026-10-31 — инструкции пользователей сведены в [`manuals/`](manuals/README.md):**
> по роли DOCX для заказчика + текст в Markdown, сверено с кодом. Удалены три
> параллельных набора: `guides/USER_GUIDE_*`, `ADMIN_GUIDE`, `RBAC_ADMIN_GUIDE`,
> `user-guide/`, `access-control/guides/` (таблица «было → стало» — в каталоге).
> В `guides/` остался только `SHIFTS.md`. Заодно поправлены роли в
> `product/OVERVIEW.md`, `PRD.md`, `BUSINESS_PROCESSES.md` (документы — через бот),
> `tech/ROLES_AND_ACCESS.md`.

> **2026-10-31 — аудит и синхронизация с кодом (вторая часть дня):**
> - `tech/API_REFERENCE.md` — перечень §2 пересобран с собранного приложения: 231 операция + 4 WS
>   (было 156), гейты — действия каталога (`require_action`) вместо `require_roles`, лимиты из
>   limiter'а; добавлены лифты, мониторинг отключений, платежи, «Роли и права», пул/claim/complete/problem.
> - `tech/SHIFTS_AND_ASSIGNMENT.md`, `tech/REQUESTS.md` — SmartDispatcher и `RequestAssignmentEngine`
>   сняты (BUG-148): назначение заявок — `services/dispatch.py` + авто-менеджер; пакеты вместо
>   файлов-монолитов, ссылки `файл:строка` → «файл + символ».
> - `tech/DATA_MODEL.md` (head 018 → 028: rbac_*, simple_mode, roles jsonb, executed_at,
>   return_count, шифрование документов, news_*), `ARCHITECTURE*.md` (+`uk-news-watcher`, платежи на
>   схеме, карта доменов: RBAC, ИИ-менеджер, отключения, медиа), `LOCALIZATION_GUIDE.md` (+`uz_cyrl`),
>   `frontend/README.md` (гейты действиями, чек-лист новой страницы вместо архивного DEVELOPMENT.md),
>   `MATERIALS_MODULE.md`/`ELEVATORS_MODULE.md` (гейты действиями, пути), `NEWS_WATCH.md`,
>   `PAYMENT_CONTROL.md`, `ops/RUNBOOK.md`, корневой `README.md`, `development/known-constraints.md` (DEAD-14 снят).
> - Не трогались исторические снимки: `Archive/`, `audit/`, `superpowers/`, `modernization/`,
>   датированные планы RBAC, баг-репорты.

> **A9-P3-28 (2026-09-23) — вторая волна чистки корня `docs/`:** 18 исторических
> отчётов/устаревших справочников — в
> [`Archive/2026-09-23-root-reports/`](Archive/2026-09-23-root-reports/README.md)
> (таблица замен там же), аудиторские/security-отчёты — в `audit/` (туда же
> пентест `codex_audit.md` из корня репо и бывший корневой каталог `audit/` →
> `audit/2026-03-system-analysis/`). Пути в таблицах ниже — на момент аудита.

> **A9-P3-27 (2026-09-23) — README/ARCHITECTURE догнали код:** корневой
> `README.md` (group-intake-бот, `payment_control`, overlay'и, `doppler run`,
> ссылка на uk-deploy вместо дубля команд деплоя, линт из чекаута),
> `tech/ARCHITECTURE.md` (+контроль платежей §3.6, +«Лифты» §3.7, хрупкие
> ссылки `файл:строка` заменены на файл + символ/compose-сервис, битые ссылки
> на архивные доки убраны), `DOCKER_SETUP.md` переписан (без SQLite-ветки и
> `docker-compose` v1), устаревшие комментарии `ci.yml`.

> **Волна 3 (2026-08-25) — продуктовое ТЗ, бизнес-процессы и актуализация
> канона под состояние кода августа** (Group Intake, менеджерская приёмка,
> инвариант «В работе ⟺ исполнитель», авто-активация смен, переназначение):
> 1. ✅ Создан **`product/PRD.md`** — полноценное продуктовое ТЗ (персоны,
>    сценарии, FR/NFR по 16 модулям, метрики, риски).
> 2. ✅ Создан **`product/BUSINESS_PROCESSES.md`** — сквозные бизнес-процессы:
>    онбординг жителя и сотрудника, путь заявки по уровням (житель → система →
>    менеджер → исполнитель → приёмка), смены, Group Intake, доступ, счётчики.
> 3. ✅ Создан **`tech/ARCHITECTURE_DIAGRAMS.md`** — контейнерная схема (включая
>    `uk-group-intake-bot`), модульные схемы, ER всех четырёх хранилищ
>    (основная БД, access-домен, `uk_media`, ресурсы), Redis-контракт.
> 4. ✅ Актуализированы: `tech/REQUESTS.md` (пакет workflow, ASSIGN_GROUP,
>    acceptance_mode, источники создания, переназначение),
>    `tech/SHIFTS_AND_ASSIGNMENT.md` (авто-активация planned→active),
>    `tech/ARCHITECTURE.md` (+group-intake-bot), `tech/DATA_MODEL.md` (head 014,
>    удалённые quarterly-таблицы, новые сущности), `tech/API_REFERENCE.md`
>    (+monitored-groups, +for_category, +employees-эндпоинты),
>    `tech/ROLES_AND_ACCESS.md` (+resource_meter_entry, +staff_group),
>    `product/OVERVIEW.md` (актуальный жизненный цикл, канал групп),
>    гайды APPLICANT/EXECUTOR/MANAGER (группы, авто-смены, staff-приёмка).

> **AUD5-PRAC-7 (2026-07-26): все 🔴 и ⚫ из корня `docs/` физически перенесены** в
> [`Archive/2026-07-26-stale-docs/`](Archive/2026-07-26-stale-docs/README.md) —
> 23 файла. Пути в таблицах ниже указаны как были на момент аудита 2026-07-06;
> сами файлы теперь в архиве, там же таблица «что устарело и куда смотреть
> вместо этого». Причина переноса: пометка 🔴 в этой матрице не защищает — файл
> открывают по имени, а не через индекс. Поэтому статусы 🔴/⚫ в корне `docs/`
> впредь не оставляем: либо правим документ, либо архивируем.
>
> Не перенесены осознанно: `uk_management_bot/README.md` и `frontend/README.md`
> (🔴, но это README сервисов — их место в дереве кода, переписывать надо, а не
> архивировать), `DEPLOYMENT_CHECKLIST.md` и `DOCKER_SETUP.md` (🟡/«исправлено»).

> Аудит от **2026-07-06** (5 параллельных агентов-аналитиков, сверка доков с текущим
> кодом). Источник истины — код, не старые отчёты. Легенда статуса:
> 🟢 актуально · 🟡 частичный дрейф · 🔴 сильно устарело/вводит в заблуждение ·
> ⚫ исторический архив (не обновлять, пометить) · ❌ документация отсутствует.

## Сводка: наличие и актуальность по элементам

### Бот — ядро (заявки / роли / смены / назначение)

| Элемент | Док | Статус | Проблема |
|---|---|---|---|
| Обзор системы назначения | `docs/REQUEST_ASSIGNMENT_SYSTEM.md` | 🔴 | удалённые сервисы/хендлеры, alembic-миграция «не существует», устаревший статусный контур |
| Тех-руководство назначения | `docs/TECHNICAL_GUIDE_REQUEST_ASSIGNMENT.md` | 🔴 | `models/assignment.py`→реально `database/models/request_assignment.py`; классы `Assignment`→`RequestAssignment`; роли без inspector/system_admin |
| Комплексный референс заявок | `docs/requests.md` | 🔴 | `AssignmentOptimizer`/`GeoOptimizer` удалены (ARC-04); жив только SmartDispatcher |
| Пользовательское руководство | `docs/USER_GUIDE_REQUEST_ASSIGNMENT.md` → архив (A9-P3-28) | ⚫ | 2025-09, роли, нет приёмки/возврата; актуальное — `manuals/` |
| Система смен (референс) | `docs/shifts.md` → архив (A9-P3-28) | ⚫ | «в разработке»; не отражена декомпозиция ShiftAssignmentService (ARC-03) |
| README бота | `uk_management_bot/README.md` | 🔴 | роли, sqlite вместо PostgreSQL/alembic, «в разработке» |
| Верификация (dev/admin guides) | `uk_management_bot/VERIFICATION_SYSTEM_*.md` | 🟡 | подсистема жива, сверить экраны вручную |
| Анализ смен / приёмка | `SHIFT_SYSTEM_ANALYSIS.md`, `TASK_16_*`, `TASK_17_*` | ⚫ | исторические отчёты — пометить архивом |
| **Декомпозиция ShiftAssignmentService (5 классов)** | — | ❌ | нет живого тех-описания |

### API (`/api/v2/*`)

| Элемент | Док | Статус | Проблема |
|---|---|---|---|
| **Единый перечень эндпоинтов + RBAC-матрица** | — | ❌ | OpenAPI в prod off, репо-снапшота нет |
| Materials-API v1 (`/api/v2/materials`) | `docs/MATERIALS_MODULE.md` | ⚫ | удалён из кода (2026-12-10); замена — прокси `/api/v2/accounting`, `docs/tech/ACCOUNTING.md` |
| Web-auth (cookie `uk_access`, MFA/OTP) | — | ❌ | `AUTH_P1/2/3` описывают **бот**, а не 8 HTTP-эндпоинтов `auth/router.py` |
| Edge-allowlist контракт | `docs/audit/2026-06-07-infrasafe-edge-allowlist-contract.md` | 🟡 | нет materials; есть удалённый notifications |
| Stats-API + ARC-06 stats_service | — | ❌ | не зафиксировано |
| `AUTH_P1/P2/P3_COMPLETED.md` | те же | ⚫ | бот-отчёты, пометить архивом |

### Frontend (дашборд)

| Элемент | Док | Статус | Проблема |
|---|---|---|---|
| README фронта | `frontend/README.md` | 🔴 | стоковый Vite-шаблон, 0 строк о проекте |
| Dev-запуск (`npm run dev` :5173 vs :3002) | `README.md` | 🔴 | «hot-reload на :3002» — ложь, там nginx-сборка |
| Набор локалей | `README.md`, `CLAUDE.md` | 🔴 | заявлен `en.json`, которого нет (реально `{ru,uz}`) — **исправлено** |
| i18n-конвенции фронта | — | ❌ | `LOCALIZATION_GUIDE` только про бот |
| «Как добавить раздел/роут» | — | ❌ | реальный процесс = 4-5 файлов |
| MaterialsPage (раздел) | `docs/MATERIALS_MODULE.md` | ⚫ | склад v1 удалён из кода (2026-12-10); замена — панель `/dashboard/accounting`, `docs/tech/ACCOUNTING.md` |
| RBAC-константы ролей | `frontend/src/constants/roles.ts` (inline JSDoc) | 🟢 | отличная inline-дока |
| Архплан / UX-аудит фронта | `docs/modernization/architecture-plan.md`, `docs/ux-audit-report.md` | ⚫ | до-модернизационный AS-IS, всё уже реализовано |

### Данные / Инфра / Деплой

| Элемент | Док | Статус | Проблема |
|---|---|---|---|
| Схема БД | `docs/DATABASE_SCHEMA_ACTUAL.md` | 🔴 | 23 таблицы (2025-10), нет access_control (025–035) и materials (036); документирует удалённую `users.role` |
| Индекс БД | `docs/DATABASE_README.md` | 🔴 | «27 таблиц», «Alembic — Week 3» (уже боевой, head=036) |
| Чек-лист деплоя | `docs/DEPLOYMENT_CHECKLIST.md` | 🔴 | ссылается на несуществующий `docker-compose.production.yml` — **исправлено** |
| Откат | `docs/ROLLBACK.md` | 🟡 | те же команды через несуществующий compose — **исправлено** |
| Troubleshooting | `docs/TROUBLESHOOTING.md` | 🔴 | контейнеры `*-dev`, таблица `assignments` — не существуют |
| Docker Setup | `docs/DOCKER_SETUP.md` | 🟢 | переписан 2026-09-23 (A9-P3-27): все compose-файлы, без SQLite-ветки; прод-команды — ссылкой на uk-deploy |
| Quick Start / Development | `docs/QUICK_START.md`, `docs/DEVELOPMENT.md` | 🔴/🟡 | pre-Docker `python main.py`, SQLite-легаси |
| Entrypoints | `scripts/entrypoint-{api,bot}.sh` | 🟢 | api авто-гонит alembic, bot — нет |
| Media-сервис | `media_service/README.md` | 🟡 | порты standalone vs overlay 8009 |
| **Runbook свежих мин** (orphan uk-caddy, .env dup-key, порты, allowlist, stale-chunk) | — | ❌ | знания только в agent-memory |

### Сквозные домены

| Элемент | Док | Статус | Проблема |
|---|---|---|---|
| Модуль «Склад материалов» (v1) | `docs/MATERIALS_MODULE.md` | ⚫ | удалён из кода (2026-12-10), таблицы до шага 2.8b; замена — «Материалы v2», `docs/tech/ACCOUNTING.md` |
| Access-control ТЗ | `docs/access-control/TECHNICAL_SPEC.md` v1.4 | 🟡 | статус «до реализации», а модуль в проде |
| Access-control модель/деплой/README | `DATA_MODEL_PILOT.md`, `DEPLOYMENT_CHECKLIST.md`, `access_control/README.md` | 🟢 | актуальны (порт 8086/8087 уточнить) |
| **ANPR-камеры DS-TCG205-B (топология Б)** | — | ❌ | решение владельца только в `~/.claude/plans`, в репо нет; TECHNICAL_SPEC §18 держит вопрос открытым |
| Локализация (бот) | `docs/LOCALIZATION_GUIDE.md` | 🟡 | нет фронт-i18next, `status_display.py`, `address_helpers`; битая ссылка `check_localization.py` |
| Безопасность (актуальный SoT) | `AUDIT_REPORT.md` (корень) | 🟢 | аудит #9 (2026-09-22); пункты A9-* трекаются в `docs/audit/2026-05-20-backlog.md` |
| Security-снимки | `docs/SECURITY_AUDIT_FINAL.md`, `docs/SECURITY_STATUS.md` | 🔴 | 15.10.2025 «0 critical / PRODUCTION READY» — противоречат MFA-bypass (SEC-01) |

## Приоритеты (что делать)

**Сделано этим аудитом:**
1. ✅ Создан `docs/MATERIALS_MODULE.md` (был ключевой пробел — задеплоенный домен без доков).
2. ✅ Создан этот статус-отчёт.
3. ✅ Исправлен дрейф локалей (`{ru,uz,en}`→`{ru,uz}`) в `README.md` и `CLAUDE.md` + hot-reload.
4. ✅ Пометки-баннеры на вводящих в заблуждение доках (security-снимки, архплан фронта, TASK_16/17, SHIFT_SYSTEM_ANALYSIS).
5. ✅ Починены прод-команды в `DEPLOYMENT_CHECKLIST.md` / `ROLLBACK.md` (реальный compose-стек).

**Волна 2 (2026-07-06) — создан канонический комплект (`docs/product`, `docs/tech`, `docs/guides`, `docs/ops`):**
6. ✅ Продуктовое описание `product/OVERVIEW.md` + архитектура `tech/ARCHITECTURE.md`.
7. ✅ `tech/REQUESTS.md`, `tech/SHIFTS_AND_ASSIGNMENT.md` (5 классов движка), `tech/DATA_MODEL.md`, `tech/API_REFERENCE.md`.
8. ✅ Перегенерирован `DATABASE_SCHEMA_ACTUAL.md` (~56 таблиц, +access_control +materials, убран `users.role`).
9. ✅ Ролевые инструкции `guides/{APPLICANT,EXECUTOR,MANAGER,INSPECTOR,ADMIN}.md`.
10. ✅ `ops/RUNBOOK.md`, переписаны `DEVELOPMENT.md` и `frontend/README.md`, расширен `LOCALIZATION_GUIDE.md`.
11. ✅ Баннеры-указатели на устаревших `REQUEST_ASSIGNMENT_SYSTEM.md`/`TECHNICAL_GUIDE_REQUEST_ASSIGNMENT.md`/`shifts.md`; фикс `requests.md` (убраны удалённые оптимизаторы); статус `access-control/TECHNICAL_SPEC.md` → «реализовано».

**Осталось (по согласованию):**
- 🟡 Внести ТЗ ANPR (топология Б, `~/.claude/plans/anpr-hikvision-camera-tz-v2.md`) в `docs/access-control/`.
- 🟡 Обновить сам файл контракта `docs/audit/2026-06-07-infrasafe-edge-allowlist-contract.md` (+materials, −notifications) — сейчас поправка отражена в `tech/API_REFERENCE.md`.
- 🟡 Пометить/удалить `TROUBLESHOOTING.md`, `QUICK_START.md` (заменены `ops/RUNBOOK.md`) — сейчас частично устарели.
- 🟡 Опционально: версионируемый OpenAPI-снапшот `/api/v2/*` (сейчас перечень — в `tech/API_REFERENCE.md`).

**✅ Решено (2026-07-06): `admin` vs `system_admin` — разные роли.** `admin` — общий
управленческий администратор (≈ manager, ~116 authz-сайтов), НО не в каноническом реестре
`USER_ROLES` (код-долг). `system_admin` — админ модуля контроля доступа. Access-control RBAC
(`registry.py`) использует manager/system_admin/security_operator, `admin` не участвует.
Зафиксировано в новом **[tech/ROLES_AND_ACCESS.md](tech/ROLES_AND_ACCESS.md)** (модель ролей +
матрица доступа + RBAC access-control). Гайды ADMIN/MANAGER обновлены.

**Открытый код-долг (не документация):** роль `admin` отсутствует в реестре `USER_ROLES`
(бот `constants.py`/`settings.py`/`enums.py` + фронт `roles.ts`) и не покрыта parity-тестом,
хотя используется в ~116 authz-проверках. Асимметрия: `system_admin` не проходит на основной
`/dashboard/*`, `admin` — не в access-control. Консолидация роли — решение владельца.
