# UK Management — справочник REST/WS API

> _Последнее редактирование: 2026-12-05_

**Приложение:** FastAPI `UK Management API` v2.0.0 (`uk_management_bot/api/main.py`), контейнер `uk-management-api`.
**Префиксы:** `/api/v2/*` (REST), `/ws/v2/*` (WebSocket); часть служебных путей смонтирована по абсолютным путям.
**Источник истины:** роутеры `uk_management_bot/api/**/router.py` + `api/main.py` + `api/dependencies.py`; машинно-точный контракт — снапшот [`openapi.json`](openapi.json).
**Дата:** 2026-08-25.

> В прод interactive-docs выключены (`docs_url/redoc_url/openapi_url = None` при `DEBUG=False`) — публичная схема увеличивает поверхность для скрейпа.
> Взамен схема лежит в репозитории: [`openapi.json`](openapi.json) (AUD5-PRAC-8). Генерируется `python3 scripts/dump_openapi.py`, сверяется CI-шагом `OpenAPI snapshot gate` — изменение публичного контракта обязано быть видно в диффе PR, а не обнаруживаться потребителем в проде.
> Объём: **156 REST-операций на 132 путях** (по `openapi.json`) + 3 WebSocket, в **23 подключаемых роутерах** (`main.py:134-157`). Отдельный сервис access-api подключает ещё 14 своих роутеров (`access_control/app/main.py:114-127`) — они не входят в это приложение (§6).

---

## 1. Модель аутентификации

- **Web SPA:** httpOnly-cookie `uk_access` (JWT доступа, `Path=/uk/`) + `uk_refresh` (`Path=/uk/api/`). Устанавливаются логином, ротируются при `/refresh` (`auth/router.py:45`, `:58`).
- **TWA (Telegram Mini App):** Bearer-токен в заголовке `Authorization` (cookie в Telegram WebView ненадёжны) — токены возвращаются в теле ответа.
- Данные входа Telegram (Widget и `initData`) принимаются, только если `auth_date` не старше 300 с и не дальше 60 с в будущем; `initData` без поля `user` отклоняется (A14-04, `auth/service.py`).
- Проверка: `get_current_user` берёт токен из cookie `uk_access` → legacy cookie `access_token` → заголовка `Authorization: Bearer` (`dependencies.py:44`). `status='blocked'` → 403; невалидный токен → 401.

### RBAC-зависимости (`api/dependencies.py`)

| Зависимость | Проверка | Строка |
|-------------|----------|--------|
| `get_current_user` | валидный токен, `status != blocked` | `dependencies.py:44` |
| `require_roles(*roles)` | одна из ролей ∈ `user.roles` | `dependencies.py:84` |
| `require_approved_roles(*roles)` | роль ∈ `user.roles` **И** `status='approved'` | `dependencies.py:94` |

Роли берутся из `user.roles` (JSON/CSV) через `parse_roles_safe`, с legacy-fallback (`dependencies.py:13`). Роли системы: `applicant`, `executor`, `manager`, `inspector`, `system_admin`.

---

## 2. Полный перечень эндпоинтов

### 2.1. Auth — `/api/v2/auth` (`auth/router.py`)

Весь роутер за `auth_ratelimit_guard` (fail-closed при деградации rate-limit backend, `router.py:34`).

| Метод | Путь | RBAC | Rate-limit | Назначение |
|-------|------|------|-----------|-----------|
| POST | `/telegram-widget` | публичный | 10/min | Логин через Telegram Login Widget (web, ставит cookie) |
| POST | `/twa` | публичный | 20/min | Логин TWA (Bearer в теле) |
| POST | `/login` | публичный | 10/min | Логин по email+паролю → инициирует MFA (OTP в Telegram) |
| POST | `/login/verify-otp` | mfa_token | 10/min | Подтверждение OTP → выдача токенов (ставит cookie) |
| POST | `/login/resend-otp` | mfa_token | 3/min | Повторная отправка OTP |
| POST | `/refresh` | cookie/тело | 20/min | Ротация access/refresh |
| POST | `/logout` | cookie/тело | 10/min | Отзыв refresh + очистка cookie |
| POST | `/set-password` | `get_current_user` | 5/min | Установка/смена пароля; смена отзывает остальные сессии пользователя |

### 2.2. Requests — `/api/v2/requests` (`requests/router.py`, `requests/stats_router.py`)

Аналитика (`/stats*`) — правила зачёта и CSV: [ANALYTICS.md](ANALYTICS.md).

| Метод | Путь | RBAC | Назначение |
|-------|------|------|-----------|
| GET | `/stats` | `require_action(requests.stats)` | Обзор периода: ось день/месяц/год, KPI + прошлое окно (`date_from`, `date_to`, `granularity`) |
| GET | `/stats/executors` | `requests.stats` | Сводка по исполнителям: выполнено/принято/возвраты/просрочки/время/оценка |
| GET | `/stats/export` | `requests.stats` | CSV принятых заявок (`executor_id` — по одному) |
| GET | `/stats/export/executors` | `requests.stats` | CSV сводки по исполнителям |
| GET | `/stats/quality` | `requests.stats` | Сроки по срочности, возвраты, оценки, отзывы |
| GET | `/stats/backlog` | `requests.stats` | Открытые сейчас: возраст, очереди, самые старые |
| GET | `/stats/addresses` | `requests.stats` | Топ домов/дворов, повторные заявки |
| GET | `/stats/channels` | `requests.stats` | Источники заявок по срезу |
| GET | `/stats/costs` | `requests.stats` | Материалы по категориям и домам |
| GET | `/kanban` | `require_roles(manager)` | Канбан-доска |
| GET | `` (список) | `get_current_user` | Список заявок (фильтр по роли; `accepted_from`+`accepted_to` — по дате приёмки) |
| GET | `/acceptance` | `get_current_user` | Заявки на приёмку жителем |
| GET | `/{request_number}` | `get_current_user` | Карточка заявки |
| POST | `` | `require_approved_roles(applicant)` | Создать заявку (житель), 20/min |
| POST | `/inspector` | `require_approved_roles(inspector)` | Создать заявку от обходчика, 20/min |
| PATCH | `/{request_number}` | `require_roles(manager, applicant, executor)` | Обновить заявку/статус, 30/min. Без доступа к заявке — единый 403 до движка переходов (A14-02): текст отказа не раскрывает её статус; `POST …/claim` в том же случае отвечает `not_eligible` |
| GET | `/{request_number}/comments` | `get_current_user` | Комментарии |
| POST | `/{request_number}/comments` | `get_current_user` | Добавить комментарий |
| POST | `/{request_number}/remind-applicant` | `require_roles(manager)` | Напомнить заявителю |

### 2.3. Call-center — `/api/v2/callcenter` (`callcenter/router.py`)

| Метод | Путь | RBAC | Назначение |
|-------|------|------|-----------|
| GET | `/search-resident` | `callcenter.use` | Поиск жителя. Диспетчер — только по номеру целиком (9 цифр, совпадение с конца); по имени и части номера — только с `residents.manage`. В ответе внутренний `id` (он же `user_id` при создании заявки), `telegram_id` не отдаётся. Удачный поиск пишется в журнал (`callcenter.resident_lookup`) |
| POST | `/requests` | `callcenter.use` | Создать заявку от лица жителя или от себя |
| GET | `/capabilities` | `callcenter.use` | Включён ли ИИ на площадке |
| POST | `/address-suggest` | `callcenter.use` | Адрес со слов звонящего → варианты справочника |
| GET | `/buildings/{id}/apartments` | `callcenter.use` | Номера квартир дома (без данных жильцов) |
| GET | `/residents/{id}/apartments` | `callcenter.use` | Квартиры найденного жителя. Без `residents.manage` — только с `?phone=<цифры номера звонящего>`, иначе 404 (A12-07) |
| POST | `/check` | `callcenter.use` | Проверка заявки перед отправкой: замечания-советы (ИИ читает описание) |

`callcenter.use` — менеджер и диспетчер (роль `dispatcher`, экран `/twa/dispatch`).

### 2.4. Profile — `/api/v2/profile` (`profile/router.py`)

| Метод | Путь | RBAC | Назначение |
|-------|------|------|-----------|
| GET | `` | `get_current_user` | Профиль |
| PATCH | `` | `get_current_user` | Обновить профиль |
| PATCH | `/role` | `get_current_user` | Переключить активную роль |
| GET | `/apartments` | `get_current_user` | Мои квартиры |
| GET | `/request-addresses` | `require_approved_roles(applicant)` | Доступные адреса для подачи заявки |

### 2.5. Shifts (менеджер) — `/api/v2/shifts` (`shifts/router.py`)

Все эндпоинты — `require_roles(manager)` (per-endpoint или через сотрудников).

| Метод | Путь | Назначение |
|-------|------|-----------|
| GET | `/employees` | Список сотрудников; фильтры `role`, `verification_status`, `has_active_shift`, `search`, `specialization` (сырой LIKE), **`for_category`** (только исполнители, чья специализация покрывает категорию заявки — канон-предикат с джокером `universal`; кормит дропдауны назначения/переназначения), **`for_specializations`** (CSV-требование шаблона смены — семантика guard'а шаблонов, fail-closed на нерезолвимых токенах; кормит модалку «Создать смену из шаблона») |
| GET | `/employees/pending` | Очередь активации pending-стаффа (инвайт-модель) |
| POST | `/employees` | Создать сотрудника |
| POST | `/employees/invite` | Создать инвайт (роль + специализации + срок) |
| PATCH | `/employees/{user_id}/approve` \| `/reject` \| `/block` \| `/unblock` \| `/delete` | Модерация сотрудника. `approve` из «отклонён» разрешён для сотрудника (единственный выход из статуса); для жителя без других ролей — 409, он переподаёт заявку в боте |
| PATCH | `/employees/{user_id}/activate` \| `/decline` | Активация/отклонение pending-стаффа (status → approved/blocked) |
| PATCH | `/employees/{user_id}/name` | Правка ФИО (одной строкой) |
| PATCH | `/employees/{user_id}/meter-entry` | Выдать/снять капабилити контролёра показаний (`resource_meter_entry`) |
| PUT | `/employees/{user_id}/specializations` | Задать специализации исполнителя из карточки (пустой список — снять все); аудит `specializations_updated` |
| GET | `/employees/deleted` | Удалённые сотрудники: кто, когда и почему удалил (только чтение; восстановление — в боте) |
| GET | `/employees/{user_id}` | Карточка сотрудника |
| GET | `/employees/{user_id}/active-requests-count` | Число активных заявок |
| GET | `` | Список смен |
| GET | `/schedule` | Расписание |
| GET | `/stats` | Статистика смен |
| GET | `/transfers` | Список передач |
| POST | `/transfers/{transfer_id}/handle` | Обработать передачу |
| GET/POST | `/templates`, `/templates/{template_id}` (GET/PATCH/DELETE) | CRUD шаблонов смен |
| POST | `/from-template` | Создать смены из шаблона |
| GET | `/{shift_id}` | Карточка смены |
| POST | `` | Создать смену |
| PATCH | `/{shift_id}` | Обновить смену |
| POST | `/{shift_id}/reassign` | Переназначить |
| DELETE | `/{shift_id}` | Удалить |
| POST | `/{shift_id}/end` | Завершить смену |

### 2.6. Executor shifts — `/api/v2/executor/shifts` (`shifts/executor_router.py`)

Все — `require_roles(executor)`.

| Метод | Путь | Назначение |
|-------|------|-----------|
| GET | `/current` | Текущая смена |
| GET | `/me` | Мои смены |
| POST | `/start` | Начать смену |
| POST | `/{shift_id}/end` | Завершить смену |
| GET | `/transfers` | Мои передачи |
| POST | `/transfers` | Создать передачу |
| POST | `/transfers/{transfer_id}/respond` | Ответить на передачу |

### 2.7. Addresses — `/api/v2/addresses` (`addresses/router.py` — агрегатор)

Собирает под-роутеры `stats/yards/buildings/apartments/moderation` (`addresses/router.py:36`).

| Метод | Путь | RBAC |
|-------|------|------|
| GET | `/stats` | `require_roles(manager)` |
| GET | `/yards` | `require_approved_roles(manager, inspector)` |
| POST/PATCH/DELETE | `/yards`, `/yards/{id}`, `/yards/{id}/purge` | `require_roles(manager)` |
| GET | `/buildings` | `require_approved_roles(manager, inspector)` |
| GET | `/yards/{yard_id}/buildings` | `require_approved_roles(manager, inspector)` |
| POST/PATCH/DELETE | `/buildings`, `/buildings/{id}`, `/buildings/{id}/purge` | `require_roles(manager)` |
| GET | `/buildings/{building_id}/apartments`, `/apartments/all`, `/apartments/search`, `/apartments/{id}` | `require_roles(manager)` |
| POST/PATCH/DELETE | `/apartments`, `/apartments/bulk`, `/apartments/{id}`, `/apartments/{id}/purge` | `require_roles(manager)` |
| GET | `/moderation` | `require_roles(manager)` |
| POST | `/moderation/{item_id}/approve` \| `/reject` | `require_roles(manager)` |

> `/yards` и `/buildings` GET открыты обходчику (`inspector`) — ему нужен справочник адресов для подачи заявок. `DELETE …/purge` — жёсткое удаление (за purge-гардом).

### 2.8. Materials — `/api/v2/materials` (`materials/router.py`)

Все эндпоинты — `require_approved_roles("manager", "system_admin")` (`materials/router.py:52`). Детально — в [MATERIALS_MODULE.md](../MATERIALS_MODULE.md).

| Метод | Путь | Назначение |
|-------|------|-----------|
| GET/POST | `` | Список / создать номенклатуру |
| PATCH | `/{material_id}` | Обновить карточку |
| GET | `/stock` | Остатки |
| POST | `/receipts` | Приход (партия) |
| POST | `/issues` | Расход |
| POST | `/adjustments` | Корректировка (сторно/инвентаризация) |
| GET | `/operations`, `/operations/export` | Журнал операций / экспорт CSV |
| GET | `/by-request/{request_number}` | Материалы по заявке |
| GET | `/procurement`, `/procurement/export` | Закупки / экспорт |

### 2.9. Feedback — `/api/v2/feedback` (`feedback/router.py`)

| Метод | Путь | RBAC | Назначение |
|-------|------|------|-----------|
| POST | `` | `get_current_user` | Оставить жалобу/пожелание, 10/min |
| GET | `` | `require_roles(manager)` | Список обращений |
| GET | `/{fid}` | `require_roles(manager)` | Обращение |
| PATCH | `/{fid}` | `require_roles(manager)` | Ответ/смена статуса |
| GET | `/{fid}/media`, `/{fid}/media/{media_id}/file` | `require_roles(manager)` | Медиа обращения |

### 2.10. Registration — `/api/v2/registration` (`registration/router.py`)

Публичный (TWA initData), за `auth_ratelimit_guard`.

| Метод | Путь | Rate-limit | Назначение |
|-------|------|-----------|-----------|
| POST | `/start` | 10/min | Старт саморегистрации жителя (prefill) |
| POST | `/applicant` | 3/min | Завершить саморегистрацию |

### 2.11. Board config — `/api/v2` (`board_config/router.py`)

| Метод | Путь | RBAC | Rate-limit |
|-------|------|------|-----------|
| GET | `/public/board-config` | публичный | 120/min |
| PUT | `/board-config` | `require_roles(manager)` | 30/min |

### 2.12. Public — `/api/v2/public` (`public/router.py`)

| Метод | Путь | RBAC | Назначение |
|-------|------|------|-----------|
| GET | `/board` | публичный, 120/min | Анонимная витрина (агрегаты, кэш 30с) |

Под тем же префиксом смонтирован публичный роутер визуальных отчётов
(`work_reports/public_router.py`) — см. §2.16.

### 2.13. Webhooks (входящие) — `/api/v2/webhooks` (`webhooks/router.py`)

| Метод | Путь | Auth | Назначение |
|-------|------|------|-----------|
| POST | `/infrasafe/alert` | HMAC-подпись, 60/min | Приём алерта InfraSafe → заявка. 202/401/409 |

### 2.14. WebSocket — `/ws/v2` (`ws/router.py`)

Аутентификация: cookie `uk_access` → legacy `access_token` → первый WS-message. Query-путь `?token=` **снят** (SEC-03, срок депрекации 2026-09-01 истёк): токен-подобный query-параметр (`token`/`access_token`/`jwt`) отклоняется до апгрейда — HTTP 403. Требуется роль `manager` (`ws/router.py`).

| Путь | Назначение |
|------|-----------|
| WS `/kanban` | Живые обновления канбана |
| WS `/shifts` | Живые обновления смен |
| WS `/buildings` | Живые обновления справочника адресов |

### 2.15. Служебные / абсолютные пути (`api/routes/*`)

| Метод | Путь | Auth | Назначение |
|-------|------|------|-----------|
| GET | `/health`, `/api/health` | публичный | Health-check |
| GET | `/api/health/ratelimit`, `/api/health/outbox`, `/metrics` | `require_health_token` | Диагностика/Prometheus |
| GET | `/api/v2/announcements` | публичный | Объявления витрины |
| POST | `/api/v2/media/upload` | `get_current_user` | Загрузка медиа (proxy → media-service) |
| GET | `/api/v2/media/request/{request_number}` | `get_current_user` | Список медиа заявки |
| GET | `/api/v2/media/{media_id}/file` | `get_current_user` | Файл медиа |

### 2.16. Work-reports — визуальные отчёты «до/после» (`work_reports/`)

Весь модуль за фиче-флагом `WORK_REPORTS_ENABLED` (менеджерский роутер при
выключенном флаге — единый 404, не палит наличие фичи). Доменная логика — в
`services/work_report_service.py` (сага публикации с media-service).

Менеджерская часть — `/api/v2/work-reports` (`work_reports/router.py`), все
эндпоинты `require_approved_roles("manager")`:

| Метод | Путь | Назначение |
|-------|------|-----------|
| GET | `` | Список отчётов (повторяемый фильтр `?status=`, пагинация) |
| POST | `` | Создать отчёт вручную |
| POST | `/sync` | Синхронизировать черновики из завершённых заявок, 30/min |
| POST | `/autofill-pending` | Автозаполнить медиа во всех pending-черновиках |
| PUT | `/settings` | Настройки модуля (в board_config) |
| POST | `/reconcile` | Сверка publication-lock'ов с media-service (self-healing саги) |
| POST | `/reject-without-media` | Отклонить все отчёты без фото результата (`needs_media`) одной причиной; ответ `{rejected}` |
| POST | `/{report_id}/autofill` | Автозаполнить медиа отчёта |
| PATCH | `/{report_id}` | Правка черновика (медиа, адрес, дата) |
| POST | `/{report_id}/publish` | Опубликовать (сага: лок медиа в media-service → публикация) |
| POST | `/{report_id}/unpublish` | Снять с публикации |
| POST | `/{report_id}/reject` | Отклонить |
| POST | `/{report_id}/reopen` | Вернуть в черновики |

Публичная часть — `/api/v2/public/work-reports` (`work_reports/public_router.py`),
**без аутентификации** (privacy-гарды в схеме: без номера заявки, текста и user id):

| Метод | Путь | Rate-limit | Назначение |
|-------|------|-----------|-----------|
| GET | `/work-reports` | 120/min | Лента (кэш 30с; флаг off → пустой список, не 404) |
| GET | `/work-reports/{report_id}` | 120/min | Один опубликованный отчёт |
| GET | `/work-reports/{report_id}/media/{media_id}` | 300/min | Превью/файл медиа (через preview-cache media-service; флаг off → 404) |

### 2.17. Residents — `/api/v2/residents` (`residents/`)

Модуль «Жители» дашборда, все 16 эндпоинтов — `require_roles("manager")`.
Пакет-агрегатор (`residents/router.py` собирает под-роутеры): списки/карточка
(`residents.py`: ``, `/stats`, `/{resident_id}`), модерация и квартиры
(`moderation.py`: approve/block/unblock, CRUD привязок квартир), документы
(`documents.py`: метаданные и файл — зашифрованные из media-service с
расшифровкой, легаси — через Bot API; `Cache-Control: no-store`), верификация
(`verification.py`: request-documents/approve/reject; approve и reject удаляют
документы и отдают `deleted_documents`). Просмотр файла документа пишется в
журнал (`resident_document_viewed`) до выдачи, для обоих хранилищ (A12-08).

### 2.18. Auto-manager — `/api/v2/auto-manager-config` (`auto_manager/router.py`)

GET/PUT конфигурации автоназначения, `require_roles("manager", "admin")`.

### 2.19. Resource-accounting — `/api/v2/resource-accounting` (`resource_accounting/router.py`)

S2s-минтинг одноразовых launch-tickets для сервиса «Учёт ресурсов»
(`resource-accounting/backend/`, отдельный сервис в монорепо; сервисный токен
`X-Service-Token` живёт только на бэкенде):

| Метод | Путь | Auth | Назначение |
|-------|------|------|-----------|
| POST | `/ticket` | `require_roles(manager, system_admin, admin)`, 30/min | Тикет для встраиваемого раздела дашборда |
| POST | `/twa-ticket` | Telegram initData, 30/min | Тикет контролёру (роль `resource_meter_entry`) из Mini App |

### 2.20. Monitored groups (Group Intake) — `/api/v2/monitored-groups` (`group_intake/router.py`)

Реестр Telegram-групп автоматического приёма заявок; все эндпоинты —
`require_roles("manager")`, PATCH/DELETE пишут `updated_by` + audit.

| Метод | Путь | Назначение |
|-------|------|-----------|
| GET | `` | Список групп (chat_id, title, kind `residents\|staff`, `is_active`, `require_tag`, `topic_id`) |
| POST | `` | Регистрация группы (дубль chat_id → 409) |
| PATCH | `/{group_id}` | Правка: активность, тип, тег-режим `require_tag`, тема форума `topic_id` (`null` — все темы) (аудит с diff) |
| DELETE | `/{group_id}` | Снятие группы с мониторинга |

### 2.21. Модули с собственным описанием

Перечень маршрутов — в [`openapi.json`](openapi.json), правила и права — в документе модуля:

| Префикс | Документ |
|---|---|
| `/api/v2/cleaning` | [CLEANING_MODULE.md](../CLEANING_MODULE.md) |
| `/api/v2/passports` | [PASSPORT_MODULE.md](../PASSPORT_MODULE.md) |
| `/api/v2/elevators` | [ELEVATORS_MODULE.md](../ELEVATORS_MODULE.md) |
| `/api/v2/board-config/notices` | [NOTICES.md](NOTICES.md) |
| `/api/v2/news-watch` | [NEWS_WATCH.md](NEWS_WATCH.md) |
| `/api/v2/requests/stats*` | [ANALYTICS.md](ANALYTICS.md) |
| роли и права (`rbac_*`) | [RBAC.md](RBAC.md) |

> Колонка RBAC в §2 и матрица §3 частично записаны в старых терминах (`require_roles`). Действующий гейт — действия каталога (`require_action`), источник истины — `authz/catalog.py` и снимок `tests/rbac_baseline/`.

---

## 3. RBAC-матрица (группа эндпоинтов → роль → статус)

| Группа | Требуемая роль | Нужен `status` | Зависимость |
|--------|----------------|----------------|-------------|
| Auth (кроме set-password) | — (публичный/mfa) | — | rate-limit guard |
| `POST /requests` (создание) | `applicant` | **approved** | `require_approved_roles` |
| `POST /requests/inspector` | `inspector` | **approved** | `require_approved_roles` |
| `PATCH /requests/{n}` | `manager` \| `applicant` \| `executor` | любой (не blocked) | `require_roles` |
| Requests read (`kanban`, `stats`, `remind`) | `manager` | любой | `require_roles` |
| Requests read (list/detail/comments/acceptance) | любая (аутентиф.) | любой | `get_current_user` |
| Call-center | действие `callcenter.use` (менеджер, диспетчер) | любой | `require_action` |
| Profile (кроме request-addresses) | любая (аутентиф.) | любой | `get_current_user` |
| Profile `/request-addresses` | `applicant` | **approved** | `require_approved_roles` |
| Shifts (менеджерские) | `manager` | любой | `require_roles` |
| Executor shifts | `executor` | любой | `require_roles` |
| Addresses (запись + большинство GET) | `manager` | любой | `require_roles` |
| Addresses `/yards`,`/buildings` GET | `manager` \| `inspector` | **approved** | `require_approved_roles` |
| Materials (всё) | `manager` \| `system_admin` | **approved** | `require_approved_roles` |
| Feedback POST | любая (аутентиф.) | любой | `get_current_user` |
| Feedback чтение/ответ | `manager` | любой | `require_roles` |
| Board config PUT | `manager` | любой | `require_roles` |
| Work-reports (менеджерские) | `manager` | **approved** | `require_approved_roles` |
| Public work-reports | — (публичный) | — | rate-limit + фиче-флаг |
| Residents (всё) | `manager` | любой | `require_roles` |
| Auto-manager config | `manager` \| `admin` | любой | `require_roles` |
| Resource `/ticket` | `manager` \| `system_admin` \| `admin` | любой | `require_roles` |
| Resource `/twa-ticket` | — (TWA initData + роль `resource_meter_entry`) | — | initData bot-token'ом |
| Registration | — (TWA initData) | — | rate-limit guard |
| Webhooks | — (HMAC) | — | подпись InfraSafe |
| WebSocket `/ws/v2/*` | `manager` | любой | JWT в payload |
| Health/metrics | `require_health_token` | — | сервис-токен |
| Media proxy | любая (аутентиф.) | любой | `get_current_user` |

> `require_roles` не проверяет `status` (кроме `blocked`, отсекается в `get_current_user`). `require_approved_roles` дополнительно требует `status='approved'` — вешается точечно на создание заявок и адресные GET, чтобы не ломать онбординг pending-пользователей (`dependencies.py:94`).

---

## 4. Контракт web-auth (детально)

Флоу входа по паролю с MFA через Telegram-OTP:

```
POST /login {email,password}
  → 200 {mfa_required:true, mfa_token}      (OTP отправлен в Telegram)
  → 401 Invalid credentials | 403 not approved | 400 Telegram не привязан | 503 OTP не отправлен
POST /login/verify-otp {mfa_token, code}
  → 200 {access_token} + Set-Cookie uk_access, uk_refresh
  → 401 MFA expired / неверный код
POST /login/resend-otp {mfa_token}  → {ok:true}   (3/min)
```

Логин через Telegram Widget (без пароля/OTP): `POST /telegram-widget` — HMAC проверяется по сырому телу запроса (не по модели, иначе None-поля ломают хэш, `router.py:120`); пользователь должен быть `approved`.

**Cookies (`auth/router.py:45`):**

| Cookie | Path | Содержимое | TTL |
|--------|------|-----------|-----|
| `uk_access` | `/uk/` | JWT доступа | `ACCESS_TOKEN_EXPIRE_MINUTES` |
| `uk_refresh` | `/uk/api/` | значение refresh-токена (в БД хранится хэш) | web: `REFRESH_TOKEN_EXPIRE_DAYS` (7д); TWA: 24ч |

Флаги: `httponly=True`, `samesite=strict`, `secure=True` (кроме DEBUG). `Path=/uk/api/` покрывает и `/uk/api/auth/refresh`, и `/uk/api/v2/auth/refresh`.

**Refresh/logout (`router.py:256`, `:314`):**
- `/refresh`: источник токена — cookie (web) → тело (TWA, добавляет заголовок `Deprecation`). Ротация: старый refresh отзывается, выдаётся новый. TWA-токен сохраняет 24ч TTL при ротации.
- `/logout`: отзывает совпавший refresh (если есть) и безусловно чистит cookie.

**set-password (`router.py:341`):** при уже существующем пароле — требуется `current_password` (защита от захвата украденным access-токеном, AUD3-16); первичная установка — без него; минимум 8 символов. Смена пароля отзывает все остальные refresh-сессии пользователя, текущая остаётся.

**Хранение сессий:** просроченные и отозванные более 30 дней назад refresh-токены удаляет суточный цикл (`services/outbox_retention.purge_dead_refresh_tokens`, A13-06).

**Общие ответы на мусорный ввод (все маршруты):** NUL-байт в строке и число вне диапазона типа колонки → `422 {"detail": "Invalid input"}` (`api/db_error_handlers.py`, A14-03); прочие ошибки базы остаются 500. Не-ASCII в предъявленном сервис-токене (вебхук, news-watch, health) — отказ, а не 500.

**Rate-limits (slowapi):** login/verify-otp 10/min, twa 20/min, resend-otp 3/min, refresh 20/min, logout 10/min, set-password 5/min. Весь auth-роутер и registration за `auth_ratelimit_guard` — **fail-closed** при недоступности backend rate-limit (SEC-04).

---

## 5. Edge-allowlist (SEC-22)

С 2026-06-07 весь трафик `/uk/api/*` на прод-edge (Caddy/InfraSafe) проходит по **prefix-allowlist**: новый эндпоинт/префикс отдаёт **404 на edge**, пока InfraSafe не добавит его в allowlist. Контракт: [docs/audit/2026-06-07-infrasafe-edge-allowlist-contract.md](../audit/2026-06-07-infrasafe-edge-allowlist-contract.md).

Изменения относительно первоначального контракта:
- **`materials` добавлен** — префикс `/api/v2/materials` внесён в allowlist (домен склада, миграция 036).
- **`notifications` удалён** — REST-роутер `api/notifications` вырезан (DEAD-08/PR-11: 0 вызовов с фронта, закрыт allowlist'ом; `main.py:33`). Модель `Notification` и бот-уведомления живы, но HTTP-эндпоинтов уведомлений больше нет.

> ⚠️ При добавлении нового эндпоинта: проверить, что префикс есть в allowlist InfraSafe. Замечен кейс, когда `profile/` со слэшем не матчил bare `/api/v2/profile` → 404 на edge (маскировался под ошибку MFA).

---

## 6. Домен access_control — отдельный сервис

Эндпоинты СКУД/ANPR/шлагбаумов (allow-путь, заявки на доступ, приёмка кода охраной, въезд/выезд) обслуживаются **отдельным сервисом** (образ `Dockerfile.access`), их **нет** в этом FastAPI-приложении (`api/main.py`). Данные — 22 таблицы домена access_control (см. [DATABASE_SCHEMA_ACTUAL.md §1.2](../Archive/2026-07-26-stale-docs/DATABASE_SCHEMA_ACTUAL.md)).
