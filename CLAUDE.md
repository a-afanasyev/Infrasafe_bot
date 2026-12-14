# CLAUDE.md — UK Management System

> _Последнее редактирование: 2026-12-12_

## Scope

Монорепо: Telegram-бот управления ЖК (aiogram 3 + Python 3.11), REST API (FastAPI), и React-дашборд (Vite + TypeScript + shadcn/ui).

## Goal

Система управления заявками жилого комплекса: жители подают заявки, исполнители выполняют, менеджеры контролируют. Основные роли: applicant, executor, manager, inspector (+ охрана, админы, инженер). Инструкции пользователей — `docs/manuals/` (DOCX + md). Два языка: RU, UZ.

## Audience

Один разработчик (full-stack), управляет всем стеком. Предпочитает прямые действия, минимум лишних слов.

## Core Rules

- **Язык общения**: русский, если не указано иное.
- **Контейнеры**: бот = `uk-management-bot`, API = `uk-management-api`, фронт = `uk-frontend`, БД = `uk-postgres`, кэш = `uk-redis`, юзербот новостей = `uk-news-watcher` (профиль `news-watch`).
- **Тесты бота**: два набора (оба в CI): unit/handlers/services — `pytest -q` (testpaths=`uk_management_bot/`); API + интеграция/SSOT-гейты — `pytest -q tests/api tests/services` (sqlite-conftest'ы, второй набор гоняется с `INFRASAFE_WEBHOOK_ENABLED=true`). Корневой top-level `tests/*.py` удалён (был заброшенный legacy).
  - **Эталон перед мержем — `make test-ci`**: свежая сборка образа + одноразовые postgres/redis + оба набора раздельно, один-в-один с CI-джобой `backend-tests` (`scripts/test-ci-local.sh`).
  - `make test` / `docker exec uk-management-bot pytest` — быстрая петля, НЕ эталон: образ печётся (код = момент сборки), в живой контейнер во время отладки попадают файлы через `docker cp`, и в образе нет `docker-compose*.yml` — SSOT-гейт `test_compose_secret_env_ssot.py` там падает тремя FileNotFoundError при зелёном CI. Прод-образ бота собирается БЕЗ pytest (`INSTALL_DEV=false` по умолчанию, A9-P2-19) — для этой петли собирать `make build-bot` (передаёт `--build-arg INSTALL_DEV=true`).
- **Тесты фронта**: `cd frontend && npm test` (или `npx vitest`).
- **Rebuild бота**: `docker compose build app && docker compose up -d app` (сервис называется `app`; `uk-management-bot` — имя контейнера, build/up по нему не работают).
- **Локализация бота**: файлы `config/locales/ru.json`, `config/locales/uz.json`; `uz_cyrl` (кириллица) — НЕ файл, строится транслитерацией uz.json (`utils/uz_translit.py`), ручные правки только в `uz_cyrl.overrides.json`. Функция `get_text(key, language=lang)`. Статусы через `utils/status_display.py`. Адреса через `utils/address_helpers.py:localize_address()`.
- **Локализация фронта**: `frontend/src/i18n/locales/{ru,uz}.json`, библиотека i18next.
- **Роли в БД**: `user.roles` — JSON-массив строк, `user.active_role` — режим меню (прав не даёт). Не использовать устаревшее поле `user.role`.
- **Права (RBAC)**: только через действия каталога `uk_management_bot/authz/catalog.py` — `require_action("<ключ>")` (API/бот), `can()`/`has_action_roles()`, фронт `useCan()`. Гейты по именам ролей запрещены тестом; снимок прав `tests/rbac_baseline/` (красный = изменились полномочия). Новое действие → `python -m uk_management_bot.authz.export --write` + перевод `rbac.actionTitles` (ru/uz). Права ролей и свои роли меняет суперадмин (`ADMIN_USER_IDS`) в вебе «Роли и права» — переопределения в таблицах `rbac_*` (alembic 023) поверх каталога. Детали → `docs/tech/RBAC.md`.
- **Номера заявок**: формат `YYMMDD-NNN` (строка, не int). Сервис: `RequestNumberService`.
- **Миграции/деплой**: `alembic upgrade head` + `alembic check` — CI-дрейф-гейт. ⚠️ Рутинный деплой ОБЯЗАТЕЛЬНО через `migrate`-шаг перед `up` (иначе preflight уронит контейнер), и через `doppler run --` (ARCH-106 Phase 1 — секреты приходят из Doppler, не из `.env`); `alembic stamp --purge` — ТОЛЬКО для разового пере-baseline, НЕ рутина. Детали (роли post-PR-7, provisioning, PR-7 rollout, Doppler-деплой) → `.claude/skills/uk-deploy/SKILL.md`.
- **Секреты (ARCH-106 закрыт целиком 2026-07-21)**: `app`/`api`/`access-api`/`migrate`/`resource-api`/`resource-worker` **и `media-service`** получают секреты из Doppler (`doppler run --project uk-management --config <profk|infrasafe> -- docker compose ...`), НЕ из `.env`. media подключается к БД `uk_media` под выделенной ролью `uk_media_owner` (пароль в Doppler). Carve-out (осознанно вне Doppler): PR-7 role-файлы (`.env.postgres`, `.secrets/roles/`), несекретная конфигурация. Детали → `.claude/skills/uk-deploy/SKILL.md`.
- **Аналитика заявок** (`/api/v2/requests/stats*`, `services/request_analytics/`, alembic 025 `executed_at`): «принято» = completed_at, «выполнено» = executed_at, возврат — только `returned_at`/`manager_return_reason` (не `is_returned`); автоотчёт менеджерам 1-го числа; отчёт для проверяющих органов — `.xlsx` через `/stats/report`; ИИ-разбор «Топ-10 проблем» (`/stats/problems`, фон + опрос, `requests.problems`, под `AI_MANAGER_ENABLED`, модель `AI_PROBLEMS_MODEL`). Детали → `docs/tech/ANALYTICS.md`.
- **Модуль «Лифты»** (`/api/v2/elevators`, миграции 017/018): за `ELEVATORS_ENABLED` (бот+API, одинаково для обоих сервисов) и `VITE_ELEVATORS_ENABLED` (фронт, build-arg); включён на profk (префикс в edge profk заявлен), на 105 выключен — перед включением проверить edge 105. Детали → `docs/ELEVATORS_MODULE.md`.
- **ИИ-менеджер** (`mode="ai"` автоменеджера): за `AI_MANAGER_ENABLED` (бот+API; флаг включён на обеих площадках, режим автоменеджера — в панели), общий `ANTHROPIC_API_KEY`; LLM только триаж текста, исполнитель — rule-engine; общий LLM-клиент `services/llm/`. Детали → `docs/tech/AI_MANAGER.md`.
- **Мониторинг отключений** (`/api/v2/news-watch`, миграция 028, контейнер `uk-news-watcher` = Telethon-юзербот за профилем `news-watch`): за `NEWS_WATCH_ENABLED` (api) и `VITE_NEWS_WATCH_ENABLED` (фронт, build-arg); включён на обеих площадках, префикс заявлен в edge-allowlist обеих. Детали → `docs/tech/NEWS_WATCH.md`.
- **Модуль «Уборка»** (`/api/v2/cleaning`, миграции 034/038): за `CLEANING_ENABLED` (бот+API) и `VITE_CLEANING_ENABLED` (фронт, build-arg), включён на обеих площадках с 2026-11-16; префикс заявлен в edge-allowlist обеих площадок; медиа-сервис выкатывать ДО API. Первый этаж снимается тремя точками; нагрузка уборщиц — этажи + м² МОП (площади грузит `dbops/cleaning_areas_import`). Детали → `docs/CLEANING_MODULE.md`, инструкции → `docs/manuals/cleaning-*.md`.
- **Модуль «Паспорт дома»** (`/api/v2/passports`, миграция 036, форма №3824): за `PASSPORT_ENABLED` (бот+API) и `VITE_PASSPORT_ENABLED` (фронт, build-arg), включён на обеих площадках с 2026-11-21; префикс заявлен в edge-allowlist обеих площадок; медиа-сервис выкатывать ДО API. Паспорт только на дом (паспорта двора нет). Изменение схемы = `SCHEMA_VERSION`+1; после начала заполнения `alembic downgrade` не выполнять. Детали → `docs/PASSPORT_MODULE.md`, инструкции → `docs/manuals/passport-*.md`.
- **Фотофиксация** («Материалы v2», этап 0): за `PHOTO_RULES_ENABLED` + `PHOTO_RULES_FROM` (бот+API), включена на обеих площадках с 2026-12-10/11 — «Выполнена» требует фото «до» и «после», правило в каноне (`request_workflow`), факты о фото собирает раннер; контроль повторов — `PHOTO_DEDUP_ENABLED` в `media_service/.env` (миграция media 0003; 0004 — dHash похожих фото, только сигнал); «решено без выезда» — `requests.complete_no_visit`, alembic 042. План → `docs/superpowers/plans/2026-12-09-materials-accounting-v2-plan.md`.
- **Учёт материалов** («Материалы v2», этапы 1–2): за `ACCOUNTING_MODE=off|prepare|live` (бот+API), на обеих площадках `live` с 2026-12-10/11 вместе с бухгалтерией; отдельный сервис `accounting_service/` (overlay `docker-compose.accounting.yml` — в наборе `-f` обеих площадок и `deploy-host.sh`, миграции `accounting-migrate`, БД `uk_accounting` в общем postgres — роли создаёт разовый `accounting_service/provision.sql`); прокси `/api/v2/accounting` заявлен в edge-allowlist обеих площадок; роли `material_accountant`/`storekeeper`/`director` (alembic 043), права `accounting.*`; мастеру цены не отдаются (схемы `*Public`). Этап 2: черновик мастера + проведение на «Готово» (alembic 044, доведение/сторно в lifespan API), панель `/dashboard/accounting` за `VITE_ACCOUNTING_ENABLED`. Этап 3: потребность `kind=need`, закупки (порог `ACCOUNTING_PURCHASE_THRESHOLD`), инвентаризация с «ждёт склад» (alembic 045), склад в TWA (`/twa/stock`, бот-кнопка «📦 Склад»). Этап 4 за `ACCOUNTING_LEDGER_ENABLED` (только API, включён на обеих): правила проводок, пересборка, регистры, закрытие/переоткрытие месяца (4.1–4.2). Склад v1 удалён из кода (2.8a): таблицы живут до 2.8b — из них аналитика берёт историю затрат (`request_analytics/material_costs.py`); `/api/v2/materials` убрать из edge-allowlist. Удаление ошибочных документов и записей справочника — `accounting.records.delete` (по умолчанию только суперадмин; accounting_0003 — DELETE рантайм-роли). Справочник единиц `units` и фото позиции в media-service — accounting_0005. Детали → `docs/tech/ACCOUNTING.md`.
- **Не коммитить** без явной просьбы.
- **Не пушить** без явной просьбы.
- **Секреты** (`.env`, ключи, Doppler-токены) — никогда не коммитить, не выводить.

## Бренды фронта (InfraSafe / PROFK)

Одна кодовая база, бренд = build-arg `VITE_BRAND`. Детали брендо-слоя, токен-правило и сборка обеих ветвей → `frontend/CLAUDE.md`.

## Workflow Rules

- Перед правкой файла — прочитать его. Не предлагать изменения в непрочитанном коде.
- При исправлении бага — сначала воспроизвести (логи, тест, MCP telegram-qa), потом чинить.
- После правки бота — ребилд и рестарт контейнера, проверка логов: `docker logs uk-management-bot --tail 20`.
- Фронтенд — hot-reload, просто сохранить файл.
- Баг-репорты вести в `docs/bugs-YYYY-MM-DD.md`.
- Избегать over-engineering: не добавлять фичи, рефакторинг, типизацию и комменты за пределами задачи.

## Stop Rule

Если задача неясна, спроси. Если блокер — не пробуй brute-force, опиши проблему и предложи варианты. Не делай деструктивных git-операций (force push, reset --hard, branch -D) без подтверждения.

## Update Rule

- **Контроль платежей**: отдельный `payment_control/`, overlay `docker-compose.payments.yml`, миграции через `payment-migrate`, ключи из Doppler. Связь квартиры по `account_number`; правила и запуск → `docs/tech/PAYMENT_CONTROL.md`.

При существенных изменениях в архитектуре, стеке или рабочих процессах — обнови этот файл. Не раздувай: убирай устаревшее, держи < 100 строк.


NEVER delete the project directory or run rm -rf in the project root
