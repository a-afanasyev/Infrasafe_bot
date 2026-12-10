# UK Management — модель данных

> _Последнее редактирование: 2026-12-05_

**Назначение:** обзор доменов данных, ERD по доменам, ключевые связи и инварианты.
**Источник истины:** SQLAlchemy-модели `uk_management_bot/database/models/*.py` + миграции `alembic/versions/` (история сжата в baseline PRC-05; **head = `038`**: 019–028 — ниже в шапке, 029–038 — в §9).

⚠️ Таблицы модулей, добавленных после 028 («Новости и уведомления», «Уборка», «Паспорт дома», владельцы лицевых счетов), в диаграммы ниже не влиты — их схема описана в документах модулей (§9).
**Актуальные ER-диаграммы всех четырёх хранилищ** (основная БД + access-домен + `uk_media` + ресурсы) — [ARCHITECTURE_DIAGRAMS.md §3](ARCHITECTURE_DIAGRAMS.md).

⚠️ Изменения после 2026-07-06, ещё не влитые в диаграммы ниже:
- **Удалены** таблицы квартального планирования (`quarterly_plans`,
  `quarterly_shift_schedules`, `planning_conflicts`) — миграция 008 (AUD6-P2-31).
- **Добавлены**: `monitored_groups` (Group Intake, 012/014), `work_reports`
  (витрина «до/после»), причина возврата у заявки (009).
- **`requests` расширена**: `source_chat_id`/`source_message_id` (происхождение
  из группы, 012), `reported_by_user_id` + `acceptance_mode`
  (CHECK resident|manager — менеджерская приёмка staff-репортов, 013).
- Схемы новых сущностей — в [ARCHITECTURE_DIAGRAMS.md §3.2, §3.4](ARCHITECTURE_DIAGRAMS.md).
- **Модуль «Лифты» (017/018, в main)**: `elevators`,
  `elevator_status_events`, `elevator_maintenance_occurrences`, `elevators_config`;
  `requests` +`elevator_id` (FK SET NULL, индекс) +`elevator_operational`. Раздел 7a.

Миграции 019–028 (сентябрь–октябрь 2026):
- **019/020** — `requests`: частичный UNIQUE `uq_requests_source_message` по `(source_chat_id, source_message_id)` и CHECK «оба поля провенанса или ни одного» — одно сообщение группы даёт не более одной заявки.
- **021** — `users.simple_mode` (bool, default false): простой режим исполнителя в Mini App, включает менеджер.
- **022** — `users.roles` TEXT → **jsonb** + GIN (`jsonb_path_ops`); фильтр `roles @> '["manager"]'` (`database/roles_type.roles_contain`).
- **023/024** — админка ролей: `rbac_roles` (системные + свои роли), `rbac_role_permissions` (разрешено/запрещено по действию), `rbac_state` (версия для сброса кэша); SELECT на `rbac_*` для `access_app_rw`. Сами действия — в коде (`authz/catalog.py`), см. [RBAC.md](RBAC.md).
- **025** — `requests.executed_at`: момент «Выполнена» (аналитика исполнителей; `completed_at` — «Принято»).
- **026** — `user_documents`: зашифрованная тройка `media_id`+`encryption_key`+`document_uuid`, `file_id` nullable (§2).
- **027** — системная роль `engineer` в `rbac_roles`; `requests.return_count` — сколько раз работу вернули.
- **028** — `news_items` (сообщения внешних источников, решение LLM, модерация, outbox рассылки) и singleton `news_watch_config` — [NEWS_WATCH.md](NEWS_WATCH.md).

---

## 1. Домены данных

Основная ORM — 43 таблицы (`__tablename__` в `database/models/`), плюс домен access_control и отдельные БД `uk_media` и учёта ресурсов. Предметные домены:

| Домен | Таблицы (кратко) | Владелец |
|-------|------------------|----------|
| **Пользователи и верификация** | `users`, `user_documents`, `user_verifications`, `access_rights`, `refresh_tokens`, `invite_nonces` | бот/API |
| **Заявки** | `requests`, `request_comments`, `request_assignments`, `request_number_counters`, `ratings` | бот/API |
| **Смены и планирование** | `shifts`, `shift_templates`, `shift_schedules`, `shift_assignments`, `shift_transfers` (квартальное планирование удалено, 008) | бот/API |
| **Справочник адресов** | `yards`, `buildings`, `apartments`, `user_apartments`, `user_yards` | бот/API |
| **Коммуникации / инфраструктура** | `notifications`, `audit_logs`, `board_config`, `feedback`, `webhook_outbox`, `webhook_inbox` | бот/API |
| **Group Intake, витрина, авто-менеджер** | `monitored_groups`, `work_reports`, `auto_manager_config` | бот/API |
| **Права (RBAC-админка)** | `rbac_roles`, `rbac_role_permissions`, `rbac_state` (023) | API, читает и access-api — см. [RBAC.md](RBAC.md) |
| **Мониторинг отключений** | `news_items`, `news_watch_config` (028) | API + юзербот — см. [NEWS_WATCH.md](NEWS_WATCH.md) |
| **Склад материалов v1 (legacy)** | `materials`, `material_receipts`, `material_issues`, `material_issue_allocations` | только чтение: аналитика (`services/request_analytics/material_costs.py`); код склада удалён, таблицы — до шага 2.8b. Учёт материалов теперь в БД `uk_accounting` — см. [ACCOUNTING.md](ACCOUNTING.md) |
| **Лифты** | `elevators`, `elevator_status_events`, `elevator_maintenance_occurrences`, `elevators_config` (+2 колонки `requests`) | бот/API — см. [ELEVATORS_MODULE.md](../ELEVATORS_MODULE.md) |
| **access_control (СКУД/ANPR)** | 22 таблицы (`parking_zones`, `vehicles`, `access_passes`, `camera_events`, `access_decisions`, `barrier_commands`, …) | отдельный сервис (`Dockerfile.access`), raw-миграции 025–035 |

> `users` — центральная сущность: почти все таблицы ссылаются на `users.id` (заявитель, исполнитель, менеджер-ревьюер, автор аудита). На диаграммах эти многочисленные FK на `users` показаны выборочно, чтобы не перегружать ERD.

---

## 2. Домен «Пользователи и верификация»

```mermaid
erDiagram
    users ||--o{ user_documents : "documents"
    users ||--o{ user_verifications : "verifications"
    users ||--o{ access_rights : "granted"
    users ||--o{ refresh_tokens : "web sessions"

    users {
        int id PK
        bigint telegram_id UK
        jsonb roles "массив строк, GIN (022)"
        bool simple_mode "021"
        varchar active_role
        varchar status "pending/approved/blocked"
        varchar email UK "web-auth"
        varchar password_hash "web-auth"
        timestamptz deleted_at "soft-delete"
    }
    user_documents {
        int id PK
        int user_id FK
        enum document_type "documenttype"
        varchar file_id "legacy Telegram, NULL у новых"
        int media_id UK "blob в media-service (026)"
        bytea encryption_key "AES-GCM, ключ на документ"
        varchar document_uuid "AAD"
        enum verification_status "verificationstatus"
        int verified_by FK
    }
    user_verifications {
        int id PK
        int user_id FK
        enum status "verificationstatus"
        json requested_info
    }
    access_rights {
        int id PK
        int user_id FK
        enum access_level "apartment/house/yard"
        bool is_active
        int granted_by FK
    }
    refresh_tokens {
        int id PK
        int user_id FK "ON DELETE CASCADE"
        varchar token_hash UK
        timestamptz revoked_at
    }
```

**Инварианты / правила:**
- Роль пользователя = jsonb-массив `users.roles` + текущая `users.active_role` (режим меню, прав не даёт). Права — действия каталога (`authz/catalog.py`) с переопределениями в `rbac_*`. **Колонки `users.role` нет** — удалена до baseline PRC-05, не использовать.
- `users.status='blocked'` блокирует доступ к API (`get_current_user`, `api/dependencies.py`); `pending` не блокируется на уровне auth, отсекается действиями с `approved_only` (`require_action`).
- `access_rights` (уровень подачи заявок) — **не путать с доменом access_control** (СКУД/шлагбаумы); это разные подсистемы с похожими именами.
- Web-сессия: `refresh_tokens.token_hash` (SHA-256 значения), ротация при `/refresh`, каскадное удаление вместе с пользователем. Смена пароля отзывает остальные сессии; просроченные и отозванные более 30 дней назад строки удаляет суточный цикл (`services/outbox_retention.purge_dead_refresh_tokens`, A13-06).
- **Документы жителя** (миграция 026): новые лежат в media-service зашифрованными (AES-256-GCM, AAD = uuid:user:type), ключ — в строке `user_documents`; CHECK `ck_user_documents_storage_xor` — либо легаси `file_id`, либо полная тройка `media_id`+`encryption_key`+`document_uuid`. Документы живут, только пока проверка открыта (`verification_status` ∈ pending/requested, `deleted_at IS NULL`): любое закрытие проверки или удаление пользователя удаляет строки в той же транзакции (`services/document_purge`), страховка — триггер `trg_users_purge_closed_verification_documents`. Удаление строки = уничтожение ключа: документ недоступен в live-системе (ключ ещё живёт в WAL/бэкапах до их ротации).

---

## 3. Домен «Заявки»

```mermaid
erDiagram
    users ||--o{ requests : "author (user_id)"
    users |o--o{ requests : "executor (executor_id)"
    requests ||--o{ request_comments : "comments"
    requests ||--o{ request_assignments : "assignments"
    requests ||--o| ratings : "rating (1:1)"
    apartments |o--o{ requests : "apartment_id"
    buildings  |o--o{ requests : "building_id RESTRICT"
    yards      |o--o{ requests : "yard_id RESTRICT"

    requests {
        varchar request_number PK "YYMMDD-NNN"
        int user_id FK
        int executor_id FK
        varchar category
        varchar status "default Новая"
        varchar urgency "low/medium/high/critical"
        varchar source "bot/twa/..."
        varchar address_type "legacy/yard/building/apartment"
        int apartment_id FK
        int building_id FK
        int yard_id FK
        json media_files
        bool is_returned
        bool manager_confirmed
        timestamptz executed_at "025"
        int return_count "027"
    }
    request_comments {
        int id PK
        varchar request_number FK
        int user_id FK
        varchar comment_type "status_change/clarification/purchase/report"
        bool is_internal
    }
    request_assignments {
        int id PK
        varchar request_number FK
        varchar assignment_type "group/individual"
        int executor_id FK
        varchar status "active/cancelled/completed"
    }
    ratings {
        int id PK
        varchar request_number FK "UNIQUE"
        int user_id FK
        int rating "1-5"
    }
    request_number_counters {
        varchar day_prefix PK "YYMMDD"
        int last_seq
    }
```

**Инварианты / правила:**
- **PK заявки — строка `request_number` формата `YYMMDD-NNN`** (не int), генерируется через `RequestNumberService` из `request_number_counters` (gap-safe, монотонный; `request_number_counter.py`). Не переиспользуется после удаления заявки.
- **Адресный инвариант (CHECK `ck_requests_address_type_fk`, `request.py`):** либо `address_type IS NULL`, либо заполнен ровно один FK, соответствующий дискриминатору (`apartment`→`apartment_id`, `building`→`building_id`, `yard`→`yard_id`, `legacy`→все NULL). FK на `buildings`/`yards` — `ON DELETE RESTRICT` (защита от нарушения CHECK; каскадное удаление адресов ловит purge-гард).
- **Не более одного активного назначения** на заявку: partial-unique `uq_request_assignments_active` WHERE `status='active'` (`request_assignment.py`). История cancelled/completed сохраняется.
- **Одна оценка на заявку:** UNIQUE `uq_ratings_request_number` (`rating.py`) — идемпотентность приёмки (повторный APPLICANT_ACCEPT не создаёт дубль).
- `request_comments`/`ratings`/`request_assignments` ссылаются на `requests.request_number` (строковый FK, не на `id`).
- **Лифт заявки (016):** `requests.elevator_id` → `elevators.id` `ON DELETE SET NULL` (индекс `ix_requests_elevator_id`), `requests.elevator_operational` bool. Обе колонки nullable в БД; для `category='elevator'` их обязательность — инвариант доменного валидатора Р11 (`services/elevator_service/validation_db.py`), не CHECK: исторические заявки не переписываются. Подробнее — раздел 7a.

---

## 4. Домен «Смены и планирование»

```mermaid
erDiagram
    users ||--o{ shifts : "executor"
    shift_templates |o--o{ shifts : "template"
    shifts ||--o{ shift_assignments : "assigned work"
    requests ||--o{ shift_assignments : "request_number"
    shifts ||--o{ shift_transfers : "transfers"
    users ||--o{ shift_transfers : "from/to/assigned_by"
    quarterly_plans ||--o{ quarterly_shift_schedules : "planned shifts"
    quarterly_plans ||--o{ planning_conflicts : "conflicts"
    shifts |o--o| quarterly_shift_schedules : "actual_shift_id"

    shifts {
        int id PK
        int user_id FK
        timestamptz start_time
        varchar status "active/completed/cancelled/planned/paused"
        int shift_template_id FK
        int max_requests
    }
    shift_assignments {
        int id PK
        int shift_id FK
        varchar request_number FK
        float ai_score
        varchar status "default assigned"
    }
    shift_transfers {
        int id PK
        int shift_id FK
        int from_executor_id FK
        int to_executor_id FK
        int assigned_by FK
        varchar status "pending/assigned/accepted/rejected/cancelled/completed/expired"
        varchar reason "illness/emergency/workload/vacation/other"
    }
    shift_schedules {
        int id PK
        date date UK
        varchar status "default draft"
    }
    quarterly_plans {
        int id PK
        int year
        int quarter
        varchar status "default draft"
    }
```

**Инварианты / правила:**
- `shift_schedules.date` — UNIQUE (одно расписание на календарную дату).
- Переходы статуса `shift_transfers` валидируются в модели (`shift_transfer.py`): `pending→assigned/cancelled`, `assigned→accepted/rejected/cancelled` и т.д.; нельзя назначить передачу самому себе (`from_executor_id`).
- `shift_transfers.created_at`/`assigned_at`/… — tz-aware (REG-02/AUD3-11).
- `shift_assignments` несёт AI-скоринг (`ai_score`, `confidence_level`, `specialization_match_score`, `geographic_score`, `workload_score`) для авто-распределения заявок по сменам.
- Каскад: `shifts` → `shift_assignments`/`shift_transfers` с `cascade="all, delete-orphan"` (ORM-уровень, `shift.py`).

---

## 5. Домен «Справочник адресов»

```mermaid
erDiagram
    yards ||--o{ buildings : "ON DELETE CASCADE"
    buildings ||--o{ apartments : "ON DELETE CASCADE"
    users ||--o{ user_apartments : "resident"
    apartments ||--o{ user_apartments : "membership (moderated)"
    users ||--o{ user_yards : "extra yards"
    yards ||--o{ user_yards : "access"

    yards {
        int id PK
        varchar name UK
        bool is_active
    }
    buildings {
        int id PK
        varchar address
        int yard_id FK "CASCADE"
        int entrance_count
        int floor_count
    }
    apartments {
        int id PK
        int building_id FK "CASCADE"
        varchar apartment_number
        numeric area
    }
    user_apartments {
        int id PK
        int user_id FK "CASCADE"
        int apartment_id FK "CASCADE"
        varchar status "pending/approved/rejected"
        bool is_owner
        bool is_primary
    }
    user_yards {
        int id PK
        int user_id FK "CASCADE"
        int yard_id FK "CASCADE"
    }
```

**Инварианты / правила:**
- Иерархия «двор → дом → квартира» с каскадным удалением вниз (`Building.yard_id ON DELETE CASCADE`, `Apartment.building_id ON DELETE CASCADE`).
- UNIQUE: `uix_building_apartment` (`building_id`,`apartment_number`), `uix_user_apartment` (`user_id`,`apartment_id`), `uix_user_yard` (`user_id`,`yard_id`).
- `user_apartments.status` — модерация связи житель↔квартира (`pending/approved/rejected`); подтверждает менеджер (`user_apartment.py`).
- `user_yards` даёт доступ к доп. дворам (менеджеры нескольких дворов, жители с квартирами в разных дворах).
- `yards.has_underground_parking` (миграция 037) — галочка «Есть подземный паркинг» в форме двора. Если стоит, жители двора видят в выборе адреса заявки пункт «<двор>, подземный паркинг» (уровень `parking`, id = id двора; `services/request_address.py`). Заявка хранится как заявка уровня двора (`address_type = 'yard'`), паркинг отличает только текст `requests.address`.

---

## 6. Домен «Коммуникации / инфраструктура»

```mermaid
erDiagram
    users ||--o{ notifications : "recipient"
    requests |o--o{ notifications : "request_number_fk"
    users |o--o{ audit_logs : "actor"
    users ||--o{ feedback : "author"
    users |o--o| board_config : "updated_by SET NULL"

    notifications {
        int id PK
        int user_id FK
        varchar notification_type
        bool is_read
        varchar request_number_fk FK
    }
    audit_logs {
        int id PK
        int user_id FK
        bigint telegram_user_id "survives user delete"
        varchar action
        json details
    }
    feedback {
        int id PK
        int user_id FK
        varchar type "complaint/wish"
        varchar status "new/in_review/resolved"
        varchar source "bot/twa"
    }
    webhook_outbox {
        int id PK
        varchar event_id UK
        varchar status "pending/in_flight/sent/failed"
        varchar claim_token "lease delivery"
    }
    webhook_inbox {
        int id PK
        varchar event_id UK
        varchar outcome "accepted/ignored/rejected"
        varchar request_number
    }
```

**Инварианты / правила:**
- **`webhook_outbox`** — transactional outbox: событие пишется в одной транзакции с бизнес-изменением, доставляется воркером по claim/lease-модели (`claim_token`+`claimed_at`, CODE-01), финализация compare-and-set. Статус — закрытое множество (CHECK).
- **`webhook_inbox`** — durable-дедуп входящих InfraSafe-вебхуков (UNIQUE `event_id`); `outcome=accepted` ⇒ создана заявка (`request_number`). `outcome=rejected` (модуль «Лифты»: категория «лифт» без пригодного `uk_elevator_id` дома) ⇒ заявки нет, причина в `error`; `event_id` при этом занят — повтор того же события даёт 409 duplicate, партнёр шлёт исправленный алерт с новым `event_id`.
- `audit_logs.telegram_user_id` (BigInteger) хранится отдельно от FK, чтобы аудит переживал удаление пользователя.
- `board_config` — singleton (id=1), `updated_by` FK→users `ON DELETE SET NULL`.

---

## 7. Домен «Склад материалов» v1 (legacy)

> Код склада v1 удалён («Материалы v2»); таблицы остаются до шага 2.8b и только
> читаются аналитикой — исторические затраты по заявкам
> (`services/request_analytics/material_costs.py`). Новый учёт — отдельная БД
> `uk_accounting`, см. [ACCOUNTING.md](ACCOUNTING.md).

Историческая модель и FIFO-инварианты — в **[MATERIALS_MODULE.md](../MATERIALS_MODULE.md)**. Схема агрегата:

```mermaid
erDiagram
    materials ||--o{ material_receipts : "batches (FIFO lots)"
    materials ||--o{ material_issues : "consumption"
    material_issues ||--o{ material_issue_allocations : "cost audit"
    material_receipts ||--o{ material_issue_allocations : "source lot"

    materials {
        int id PK
        varchar name UK
        varchar unit "CHECK pcs/m/m2/l/kg/pack/set"
    }
    material_receipts {
        int id PK
        int material_id FK
        numeric qty
        numeric qty_remaining "mutable only field"
        numeric unit_price
    }
    material_issues {
        int id PK
        int material_id FK
        varchar request_number "plain string, NO FK"
        varchar doc_type "request/household/shortage"
    }
    material_issue_allocations {
        int id PK
        int issue_id FK
        int receipt_id FK
        numeric qty
    }
```

**Ключевые инварианты (кратко):** append-only + сторно; `material_issues.request_number` — plain-строка **без FK** (журнал переживает удаление заявки); `qty_remaining = qty − SUM(allocations)`; остаток = агрегат `SUM(qty_remaining)` (денормализованной таблицы нет). Подробности — в модуле.

---

## 7a. Домен «Лифты» (миграции 017/018)

Полная модель, инварианты, сервис и API — в **[ELEVATORS_MODULE.md](../ELEVATORS_MODULE.md)**. Схема агрегата:

```mermaid
erDiagram
    buildings ||--o{ elevators : "building_id"
    elevators ||--o{ elevator_status_events : "RESTRICT, append-only"
    elevators ||--o{ elevator_maintenance_occurrences : "RESTRICT"
    elevators |o--o{ requests : "elevator_id SET NULL"
    users |o--o| elevators_config : "updated_by SET NULL"

    elevators {
        int id PK
        int building_id FK
        int entrance_number
        int elevator_number
        varchar passport_number "NOT NULL"
        varchar manufacturer "NOT NULL"
        varchar serial_number "NOT NULL"
        varchar current_status "NULL until commissioned; CHECK 4 values"
        timestamptz status_since
        date contract_until
        date cert_valid_until
        smallint contract_reminder_stage "days: 0/30/14/7"
        smallint cert_reminder_stage "days"
        timestamptz downtime_reminded_at
        timestamptz contract_overdue_reminded_at "017"
        timestamptz cert_overdue_reminded_at "017"
        varchar public_code UK "CSPRNG, 32"
        bool is_public
        bool is_commissioned
        timestamptz archived_at
        int version "optimistic lock"
    }
    elevator_status_events {
        int id PK
        int elevator_id FK "RESTRICT"
        varchar event_kind "CHECK 6 kinds"
        varchar old_status
        varchar new_status
        varchar source "CHECK manual/request_hint/infrasafe/system"
        varchar request_number "plain string, NO FK"
        int actor_user_id FK "SET NULL"
        jsonb payload
    }
    elevator_maintenance_occurrences {
        int id PK
        int elevator_id FK "RESTRICT"
        varchar kind "maintenance/certification"
        date due_on
        varchar state "planned/done/cancelled"
        smallint reminder_stage "days"
        timestamptz overdue_reminded_at
        varchar request_number "plain string, NO FK"
    }
    elevators_config {
        int id PK "singleton id=1"
        jsonb data
        int updated_by FK
    }
```

**Ключевые инварианты (кратко):** место лифта уникально среди неархивных — partial-unique `uq_elevators_building_entrance_number_active … WHERE archived_at IS NULL`; статус NULL до ввода в эксплуатацию (`is_commissioned`, сервисный инвариант); дочерние таблицы — `ON DELETE RESTRICT` (лифт архивируется, не удаляется; `passive_deletes=True`); `request_number` — plain-строка без FK (история переживает удаление заявки, как `material_issues`); календарь — partial-unique `(elevator_id, kind, due_on) WHERE state <> 'cancelled'`, `done` неизменяем; стадии напоминаний хранятся в **днях**, сбрасываются сервисом при смене соответствующей даты; `public_code` — `secrets.token_urlsafe`, не переиспользуется. `elevators_config` — клон `auto_manager_config`, seed-строки нет.

---

## 8. Домен access_control (СКУД/ANPR) — вне основной ORM

22 таблицы (`parking_zones`, `edge_controllers`, `access_gates`, `access_cameras`, `access_barriers`, `vehicles`, `vehicle_apartments`, `access_rules`, `access_passes`, `resident_access_requests`, `camera_events`, `access_decisions`, `access_events`, `controller_sync_events`, `barrier_commands`, `manual_openings`, `access_audit_logs`, `parking_spots`, `parking_spot_assignments`, `access_entry_confirmations`, `vehicle_presence_sessions`). DDL — raw-миграции 025–035; ORM-моделей в `database/models/` нет (домен обслуживает отдельный сервис, образ `Dockerfile.access`). Перечень — в [DATABASE_SCHEMA_ACTUAL.md §1.2](../Archive/2026-07-26-stale-docs/DATABASE_SCHEMA_ACTUAL.md).

---

## 9. Alembic

- **Head:** `038` (история сжата: baseline `001` + seed `002` — PRC-05; 019–028 — в шапке документа). Миграции 029–038:

  | Миграция | Что добавляет | Документ |
  |---|---|---|
  | 029, 031, 035 | `users`: когда запрошен номер, когда отправлено видео о регистрации, согласие на обработку ПДн | — |
  | 032 | роль «Диспетчер» | [RBAC.md](RBAC.md) |
  | 030 | владельцы лицевых счетов (Mening Uyim) в карточке жителя | — |
  | 033 | «Новости и уведомления» | [NOTICES.md](NOTICES.md) |
  | 034, 038 | «Уборка»; площади мест общего пользования (`cleaning_building_settings.areas`) | [CLEANING_MODULE.md](../CLEANING_MODULE.md) |
  | 036 | «Паспорт дома» (четыре таблицы) | [PASSPORT_MODULE.md](../PASSPORT_MODULE.md) |
  | 037 | `yards.has_underground_parking` | §5 |
- Миграции применяет **только one-shot сервис `migrate`** под ролью-владельцем
  схемы (PR-7); api/access-api на старте делают read-only preflight
  (drift ⇒ отказ старта). Рутина — `.claude/skills/uk-deploy/SKILL.md`.
- `alembic_version` может опережать реальную схему при частичном апгрейде — сверять через `information_schema`.
