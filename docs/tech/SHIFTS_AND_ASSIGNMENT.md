# Домен «Смены и движок назначения» — техническая документация

> _Последнее редактирование: 2026-10-31_

> **Статус:** актуальная тех-версия, сверена с кодом 2026-10-31 (после ARC-03, ARC-04 и BUG-148 — снятия SmartDispatcher).
> **Истина — код.** Ссылки — «файл + символ», без номеров строк (они протухают). Где поведение неочевидно из кода — помечено «проверить вручную».
> **Связанные домены:** заявки — см. [docs/tech/REQUESTS.md](./REQUESTS.md) (движок назначения переносит и создаёт заявки-исполнитель-привязки через workflow-слой домена «Заявки»).
> **Архивные обзоры (не истина):** `docs/Archive/2026-09-23-root-reports/shifts.md` (продуктовый обзор), `docs/Archive/2026-07-26-stale-docs/SHIFT_SYSTEM_ANALYSIS.md`.

---

## 1. Обзор

Домен решает две связанные задачи:

1. **Управление сменами** — жизненный цикл смены исполнителя (создание → старт → пауза → завершение), передача смен между исполнителями, шаблоны для массового/автоматического создания.
2. **Движок назначения** — подбор исполнителя на смену (scoring, балансировка, конфликты) и назначение заявок дежурным (dispatch при создании и авто-менеджер).

Домен реализован в двух средах:

| Среда | Точка входа | Технология | Транзакции |
|-------|-------------|------------|------------|
| Telegram-бот | `handlers/shift_management/*`, `services/shift_service.py`, `services/shift_transfer_service.py` | aiogram 3, sync SQLAlchemy `Session` | синхронные |
| Web/API дашборд | `api/shifts/router/` → `api/shifts/service/` | FastAPI, `AsyncSession` | асинхронные, с `with_for_update` |

Оба тонких слоя (бот-handlers и API-router) делегируют данные/логику в сервисный слой. API-router намеренно «тонкий»: весь ORM вынесен в `api/shifts/service/` (`api/shifts/service/`, AST-гейт `tests/api/test_shifts_router_inventory.py` держит прямой ORM в роутере на нуле).

---

## 2. Модели данных

Пять таблиц (`database/models/shift*.py`):

| Модель | Таблица | Файл | Назначение |
|--------|---------|------|-----------|
| `Shift` | `shifts` | `database/models/shift.py` | Рабочая смена исполнителя (время, статус, специализация, метрики нагрузки/производительности) |
| `ShiftTemplate` | `shift_templates` | `database/models/shift_template.py` | Шаблон для создания смен (время, требуемые специализации, режим повторения) |
| `ShiftAssignment` | `shift_assignments` | `database/models/shift_assignment.py` | Привязка заявки к конкретной смене (метаданные планирования, ML-оценки) |
| `ShiftSchedule` | `shift_schedules` | `database/models/shift_schedule.py` | План покрытия на дату (планируемое/фактическое покрытие по часам и специализациям) |
| `ShiftTransfer` | `shift_transfers` | `database/models/shift_transfer.py` | Журнал/машина состояний передачи смены между исполнителями |

### 2.1 Ключевые поля `Shift` (`database/models/shift.py`)

- `user_id` (nullable) — исполнитель; `null` = неназначенная смена (`shift.py`).
- `start_time` / `end_time` (`tz-aware`) — фактическое время (`shift.py`).
- `planned_start_time` / `planned_end_time` — планируемое; бот читает именно `planned_*` в расписании, поэтому API синхронизирует их при изменениях (`shift.py`; синхронизация — `api/shifts/service/`).
- `status` — `active | completed | cancelled | planned | paused` (`shift.py`; каноничные константы — `utils/constants.py`).
- `specialization_focus` (JSON-массив) — требуемые специализации смены (`shift.py`).
- `max_requests` / `current_request_count` — ёмкость и текущая загрузка; свойства `is_full`, `load_percentage` (`shift.py`, `shift.py`).
- Метрики: `completed_requests`, `average_completion_time`, `efficiency_score`, `quality_rating` (`shift.py`).

> **Расхождение статусов (проверить вручную при доработке):** каноничный набор в коде — `active/completed/cancelled/planned/paused` (`utils/constants.py`). Архивный продуктовый обзор `docs/Archive/2026-09-23-root-reports/shifts.md` упоминает `in_transition` и статусы заявок при передаче (`active_in_shift`, `pending_transfer` и т.п.) — в коде домена смен их **нет**; это нереализованная концепция, не источник истины.

### 2.2 `ShiftTemplate` — режимы повторения (`database/models/shift_template.py`)

Два режима (`shift_template.py`, метод `is_date_included` `shift_template.py`):
- `weekday` — по дням недели (`days_of_week`, конвенция 1=Пн … 7=Вс).
- `cycle` — N рабочих / M выходных от `cycle_anchor_date` (график «сутки через трое», «5/2» и т.п.). Фаза считается как `(d - anchor).days % (on+off) < on`.

### 2.3 `ShiftTransfer` — машина состояний (`database/models/shift_transfer.py`)

Валидные переходы жёстко заданы в `update_status` (`shift_transfer.py`):

```
pending   → assigned | cancelled
assigned  → accepted | rejected | cancelled
accepted  → completed | cancelled
rejected  → pending | cancelled
cancelled → (терминал)
completed → (терминал)
```

Плюс статус `expired` (планировщик помечает истёкшие; `shift_transfer.py`). Retry-поля `retry_count/max_retries` (`shift_transfer.py`).

---

## 3. Жизненный цикл смены

### 3.1 Диаграмма состояний

```mermaid
stateDiagram-v2
    [*] --> planned: create_from_template (API)\nauto-planning (бот)
    [*] --> active: create_shift (API, сразу активна)\nstart_shift (бот, ad-hoc «я вышел»)

    planned --> active: АВТО-АКТИВАЦИЯ (джоба shift_scheduler, 3 мин)\nstart_shift (бот — активирует запланированную)\nPATCH status (API)
    planned --> cancelled: PATCH status (API)
    planned --> [*]: DELETE (только planned)

    active --> paused: PATCH status (API)
    paused --> active: PATCH status (API)

    active --> completed: end_shift / POST end\nforce_end_shift (менеджер)
    paused --> completed: POST /end (API)
    active --> cancelled: PATCH status (API)
    paused --> cancelled: PATCH status (API)

    completed --> [*]
    cancelled --> [*]

    note right of planned
        Переходы API строго валидируются:
        VALID_TRANSITIONS (api/shifts/router/shift_crud.py)
    end note
    note right of active
        Смена исполнителя — только через
        POST /shifts/{id}/reassign (REG-02),
        PATCH user_id запрещён (api/shifts/router/shift_crud.py)
    end note
```

### 3.2 Пути создания смены

| Путь | Начальный статус | Где |
|------|------------------|-----|
| Бот, исполнитель начинает смену «по факту» | `active` | `ShiftService.start_shift` (`services/shift_service.py`) |
| API, менеджер создаёт смену вручную | `active` | `service.create_shift` (`api/shifts/service/lifecycle.py`) |
| API, из шаблона на дату | `planned` | `service.create_shifts_from_template` (`api/shifts/service/templates.py`) |
| Бот, автопланирование (неделя/месяц/завтра) | `planned` | `handlers/shift_management/auto_planning.py` → `ShiftPlanningService` |

**Авто-активация расписания (PR #504, 2026-08-24 — расписание стало
источником истины).** До этого переход `planned → active` не делал никто, а
все потребители «кто на смене» (`utils/shifts._on_shift_filter`,
`auto_manager.rule_engine.select_executor`, профиль, пул заявок) требуют
`status='active'` — сотрудники стояли в расписании, но заявки не получали.
Теперь джоба №0 планировщика (`utils/shift_scheduler`, каждые 3 мин,
идемпотентные bulk-update):
- `planned` + есть исполнитель + `start_time <= now < end_time` → `active`;
- `active` + `end_time <= now` → `completed` (ad-hoc смены с `end_time NULL`
  не трогаются — их завершает человек).

**Старт смены в боте** (`services/shift_service.start_shift`): проверка роли
(`executor` или `manager`); если у сотрудника есть **запланированная** смена в
уже наступившем окне — кнопка активирует ЕЁ (заметки дописываются), а не
создаёт ad-hoc-дубль; иначе создаётся `Shift(status=active, start_time=now,
end_time=NULL)`. Аудит `SHIFT_STARTED`; уведомление исполнителю и в ops-канал шлёт хендлер `handlers/shifts.py` (`build_shift_started_message` → `send_to_user`/`send_to_channel`); TWA — `shift_lifecycle.send_shift_notify`.
**Важно:** проверка «одна активная смена на пользователя» намеренно снята —
один сотрудник может вести несколько смен разных специализаций одновременно.

**Завершение** (`services/shift_service.py` — своя смена; `161-207` — `force_end_shift` менеджером): проставляется `end_time=now`, `status=completed`, аудит `SHIFT_ENDED`, уведомление.

**API-переходы статусов** валидируются картой `VALID_TRANSITIONS` (`api/shifts/router/shift_crud.py`):
```
planned → active | cancelled
active  → paused | cancelled
paused  → active | cancelled
```
Завершение активной/приостановленной — отдельный эндпоинт `POST /{shift_id}/end` (`api/shifts/router/shift_crud.py`). Удаление — только `planned` (там же). Контент-правки запрещены после терминального статуса (`api/shifts/router/`).

**Защита от двойного бронирования:** при создании и правке времени/исполнителя проверяется пересечение с активными/планируемыми сменами через `find_overlapping_shift_for_update` (`api/shifts/service/`), использующий `with_for_update` для блокировки строки.

---

## 4. Передача смен (REG-02 / REG-03)

Передача смены — перевод владения сменой (и её активных заявок) от одного исполнителя к другому. Реализована в двух ядрах-зеркалах:

- **Бот-ядро:** `ShiftTransferService` (`services/shift_transfer_service.py`).
- **Web-зеркало:** функции в `api/shifts/service/` (async, с `with_for_update`).

### 4.1 Два сценария

**A. Прямой менеджерский reassign (без согласия получателя).**
Бот: `ShiftTransferService.reassign_shift(..., record_history=True)` (`services/shift_transfer_service.py`).
Web: `reassign_shift_web` (`api/shifts/service/web_transfers.py`) ← эндпоинт `POST /shifts/{id}/reassign` (`api/shifts/router/shift_crud.py`).
Смена сразу меняет владельца, активные заявки переносятся, пишется завершённая (`status=completed`) запись `ShiftTransfer` как история.

**B. Флоу с согласием (executor-initiated + manager assign + executor accept).**

```mermaid
sequenceDiagram
    participant E1 as Исполнитель (инициатор)
    participant M as Менеджер
    participant Sys as ShiftTransferService / api.shifts.service
    participant E2 as Исполнитель (получатель)

    E1->>Sys: create_transfer (pending)
    Note over Sys: guard: смена принадлежит E1,\nстатус planned/active,\nнет активной передачи
    Sys-->>M: notify_managers_new_transfer
    M->>Sys: assign_transfer / approve (pending→assigned, to_executor)
    Note over Sys: precheck _validate_reassign_target\nНЕ трогает shift.user_id
    Sys-->>E2: уведомление с клавиатурой ответа
    alt Принятие
        E2->>Sys: accept_transfer (assigned→accepted→completed)
        Note over Sys: перепроверка guards (гонка),\nshift.user_id = E2,\nперенос активных заявок
    else Отклонение
        E2->>Sys: reject_transfer (assigned→rejected)
        Note over Sys: shift.user_id не менялся — восстанавливать нечего
    end
```

Ключевое архитектурное решение (REG-02): на шаге `assign`/`approve` **владелец смены НЕ меняется** — смена переходит к получателю только при `accept` (`api/shifts/service/` `approve_transfer`; бот — `assign_transfer` `services/shift_transfer_service.py`). Это устраняет расхождение «assign vs фактический владелец».

### 4.2 Guard-набор целевого исполнителя

Единый для обоих ядер (`_validate_reassign_target` `services/shift_transfer_service.py`; web-зеркало inline в `reassign_shift_web` `api/shifts/service/web_transfers.py`). Возвращает error-key:
`shift_not_transferable` (нет владельца / не planned|active) · `executor_not_found` · `not_approved` (статус ≠ approved) · `not_executor` (нет роли) · `same_executor` · `spec_mismatch` (нет требуемых специализаций, `utils/specializations.has_required_specs`) · `overlap` (пересечение по времени, `with_for_update`).

### 4.3 Перенос активных заявок (status-preserving)

`_move_active_requests` (бот `services/shift_transfer_service.py`; web `_move_active_requests_web` `api/shifts/service/web_transfers.py`):
1. Скоуп — не-терминальные `ShiftAssignment` этой смены.
2. Fallback (только для `active`-смены без привязок) — по `Request.executor_id`.
3. Переносятся только заявки в активных статусах `{В работе, Закуп, Уточнение}` (`REASSIGN_MOVE_STATUSES`, `api/shifts/service/web_transfers.py`).
4. Переброска `executor_id` идёт **через allowlist-слой** `AssignmentService` / `AsyncAssignmentService.reassign_executor` — не сырым ORM (обновляет и активный `RequestAssignment`).

### 4.4 Блокировки и надёжность

- `get_transfer_for_update` / `get_shift_for_update` — `SELECT ... FOR UPDATE` (`api/shifts/service/transfers.py`, `api/shifts/service/lifecycle.py`).
- Уведомления шлются **после commit** (иначе можно уведомить о переносе, который откатился) — бот собирает `notification_jobs` и рассылает их владелец после commit (`services/shift_transfer_service.py`); web шлёт Telegram-уведомление получателю в `BackgroundTasks` (`api/shifts/router/`, `681-687`).
- `process_expired_transfers` — планировщик помечает истёкшие передачи (`services/shift_transfer_service.py`).

---

## 5. Шаблоны смен

Модель — `ShiftTemplate` (§2.2). CRUD через API (`api/shifts/router/templates.py`): list/get/create/update/delete (soft-delete через `is_active=False`, `api/shifts/service/`). Создание смен из шаблона — `POST /from-template` (`api/shifts/router/`).

Важные нюансы:
- При создании смен из шаблона на конкретную дату правила повторения (`days_of_week`/`cycle`) **намеренно не применяются** — менеджер выбрал дату вручную, это осознанный разовый override (`api/shifts/router/`).
- `planned_*` проставляются равными фактическим start/end, чтобы бот-расписание показывало реальное время (`api/shifts/service/`).
- Бот-управление шаблонами (создание, редактирование, специализации, удаление) — `handlers/shift_management/templates_a.py` и `templates_b.py`.

---

## 6. Архитектура движка назначения

### 6.1 Кто что назначает

| Механизм | Где | Что подбирает | Когда |
|----------|-----|---------------|-------|
| `ShiftAssignmentService` (фасад + 3 класса) | пакет `services/shift_assignment_service/` | **исполнителя → на смену** | планировщик (`utils/shift_scheduler.py`), `services/shift_planning_service/`, автопланирование в боте (`handlers/shift_management/`) |
| Авто-dispatch при создании | `services/dispatch.py` | **заявку → дежурному** (или группе) | сразу после создания заявки, если включён авто-менеджер |
| Авто-менеджер | `services/auto_manager/orchestrator.py` | **незабранную заявку → дежурному** | джоба `auto_manager_tick` каждые 2 минуты, в окне авто-менеджера |

> **BUG-148 (не упоминать как живое):** `SmartDispatcher` (`services/smart_dispatcher.py`) и
> `RequestAssignmentEngine` (с путём `smart_assign_request`) **удалены** — путь был мёртв с
> рождения, планировочные джобы №8/№9 сняты вместе с ним. Раньше (ARC-04) удалён кластер
> оптимизации `assignment_optimizer`/`geo_optimizer`. Заявки назначают только `dispatch.py`
> и авто-менеджер, оба через канонический workflow-слой (§8).

### 6.2 Декомпозиция `ShiftAssignmentService` (ARC-03)

До ARC-03 это был god-сервис (~1316 строк). Сейчас — пакет `services/shift_assignment_service/`:

```mermaid
flowchart TD
    Facade["ShiftAssignmentService (фасад)\nservice.py"]

    subgraph Engine["services/shift_assignment_service/"]
        SE["ScoringEngine\nscoring.py"]
        WB["WorkloadBalancer\nbalancer.py"]
        CD["ConflictDetector\nconflicts.py"]
    end

    Facade -->|"создаёт в __init__"| SE
    Facade --> WB
    Facade --> CD

    WB -.->|"зависит от"| SE
    CD -.->|"зависит от"| SE

    SE --> DB[("PostgreSQL\nShift / User / Request")]
    WB --> DB
    CD --> DB

    Facade -->|"уведомления"| NS["NotificationService"]
```

Фасад в конструкторе задаёт веса и создаёт три класса с общим `db`; `WorkloadBalancer` и
`ConflictDetector` получают ссылку на `ScoringEngine`. Общие dataclass-типы
(`ExecutorScore`, `AssignmentConflict`, `AssignmentPriority`) — в `_types.py`.

### 6.3 Таблица «класс → файл → ответственность»

| Класс | Файл | Ответственность | Вход | Выход |
|-------|------|-----------------|------|-------|
| **`ScoringEngine`** | `scoring.py` | Read-only скоринг соответствия исполнителя смене: 6 факторов + штрафы, блокировка по специализации. Без побочных эффектов. | `_evaluate_executors_for_shift(shift, executors)`, `_calculate_executor_score(shift, executor)` | `List[ExecutorScore]` / `ExecutorScore` |
| **`WorkloadBalancer`** | `balancer.py` | Балансировка: распределение смен по исполнителям, перенос от перегруженных к недогруженным. **Владеет мутациями** (`shift.user_id` + `db.commit`). | `balance_executor_workload(target_date)` | `Dict` с результатами ребаланса |
| **`ConflictDetector`** | `conflicts.py` | Read-only детекция конфликтов назначения (роль, статус, пересечение времени); переиспользует availability-score. | `_check_assignment_conflicts(shift, executor_id)` | `List[AssignmentConflict]` |
| **`ShiftAssignmentService`** | `service.py` | **Фасад.** Автоназначение исполнителей на смены, переназначение при отсутствии, аудит, уведомления. | `auto_assign_executors_to_shifts(shifts, force_reassign)`, `reassign_on_absence`, `balance_executor_workload` (делегат) | `Dict` результатов |

### 6.4 Поток «исполнитель → смена» (фасад)

```mermaid
sequenceDiagram
    participant Caller as Вызывающий (handler бота)
    participant F as ShiftAssignmentService (фасад)
    participant SE as ScoringEngine
    participant CD as ConflictDetector
    participant DB as БД
    participant NS as NotificationService

    Caller->>F: auto_assign_executors_to_shifts(shifts)
    F->>DB: _get_available_executors() (executor + approved)
    loop по каждой смене без исполнителя
        F->>SE: _evaluate_executors_for_shift(shift, executors)
        SE-->>F: List[ExecutorScore] (total_score>0)
        F->>F: сортировка по total_score desc
        loop кандидаты по убыванию (AUD3-13)
            F->>CD: _check_assignment_conflicts(shift, candidate)
            CD-->>F: List[AssignmentConflict]
            alt high/critical конфликт
                F->>F: следующий кандидат
            else ок
                F->>DB: shift.user_id = candidate, assigned_at, AuditLog SHIFT_AUTO_ASSIGNED
            end
        end
    end
    F->>NS: _notify_successful_assignments
    F->>DB: _create_assignment_audit (BATCH_ASSIGNMENT_COMPLETED)
    F-->>Caller: Dict{successful, failed, conflicts}
```

Сборка одной смены — `_assign_single_shift` (`service.py`). Кандидаты перебираются по
убыванию оценки: если у лучшего hard-конфликт (`high`/`critical`), берётся следующий
(AUD3-13). Смена остаётся неназначенной, только если конфликт у всех; в ответе —
конфликты топового кандидата. `low`/`medium` назначению не мешают.

---

## 7. Алгоритм подбора исполнителя (`ScoringEngine`)

### 7.1 Факторы и веса

Веса заданы в фасаде (`ShiftAssignmentService.__init__`) и передаются в `ScoringEngine`:

| Фактор | Вес | Метод (`scoring.py`) | Логика |
|--------|-----|-------|--------|
| specialization | 0.35 | `_calculate_specialization_match` | **Блокирующий** — общий предикат `utils/specializations.matches_required_specs` (BUG-166): достаточно одного совпадения, `universal` = «умеет всё»; не подходит → `-1.0`. Качество: точное совпадение → 1.0; покрывает все требования + лишние → 0.9; частичное → доля покрытия; смена без фокуса или совпадение по `universal` → 0.5 |
| workload | 0.25 | `_calculate_workload_score` | Чем меньше смен за ±7 дней и активных заявок, тем выше. Порог: 7 смен/нед, 10 активных заявок |
| rating | 0.15 | `_calculate_rating_score` | Нормализация `executor.rating` 1–5 → 0–1; без рейтинга — 0.5 |
| availability | 0.10 | `_calculate_availability_score` | Пересечение с другими сменами: одинаковая специализация → 0.0 (блок); разная → 0.8; отдых <8 ч → 0.7; иначе 1.0 |
| preference | 0.10 | `_calculate_preference_score` | **Заглушка** — всегда 0.5 |
| geographic | 0.05 | `_calculate_geographic_score` | **Заглушка** — всегда 0.5 |

```
total = Σ(factor_i * weight_i) − conflict_penalties
```
Штрафы `_calculate_conflict_penalties`: +0.3 при ≥5 сменах в окне ±3 дня.

> **Наблюдение:** два фактора из шести (`preference`, `geographic`, суммарный вес 0.15) — заглушки.

### 7.2 Балансировка нагрузки (`WorkloadBalancer`, `balancer.py`)

`balance_executor_workload(target_date)`:
1. Берёт `planned`-смены на дату.
2. `_analyze_workload_distribution` — загрузка по исполнителям и дисперсия; «сбалансировано», если `max-min ≤ 1` и `variance < 1.0`.
3. `_rebalance_shifts` — переносит смены от перегруженных (>avg+1) к недогруженным (<avg-1), проверяя `_can_assign_shift` (роль + approved + availability>0.5). **Мутирует** `shift.user_id` и коммитит.

### 7.3 Детекция конфликтов (`ConflictDetector`, `conflicts.py`)

`_check_assignment_conflicts(shift, executor_id)` возвращает `AssignmentConflict` с `severity`
(`low/medium/high/critical`) и `can_resolve`: `executor_not_found` (critical), `invalid_role`
(high), `invalid_status` (high), `time_conflict` (critical — через availability-score
`ScoringEngine`). Блокируют назначение `high`/`critical`; фасад в этом случае пробует
следующего кандидата (§6.4).

---

## 8. Назначение заявок (dispatch и авто-менеджер)

Обе точки меняют заявку **только через канонический workflow-слой** (`run_command_sync/async`,
системный принципал) — сырых записей `request.status`/`executor_id` нет.

### 8.1 Авто-dispatch при создании — `services/dispatch.py`

`auto_dispatch_new_request_sync/async` вызывается после commit создания (бот — `save_request`,
API/TWA/обходчик — `_persist_request`), если авто-менеджер включён:
- специализация — по категории (`get_specialization_for_category`);
- есть дежурный (нужная специализация + активная смена, наименее загружен —
  `pick_duty_executor_id` → `auto_manager/rule_engine.select_executor`) →
  `SYSTEM_DISPATCH_ASSIGN`, «Новая» → «В работе»;
- дежурного нет → `ASSIGN_GROUP`: заявка остаётся «Новая» с группой-специализацией, её
  может взять любой дежурный (`EXECUTOR_CLAIM`);
- инженерные категории — сразу инженеру (`pick_assignee_id`, `requests.engineering`).

Best-effort: ошибка dispatch не валит созданную заявку — она остаётся «Новая».

### 8.2 Авто-менеджер — `services/auto_manager/orchestrator.py`

`AutoManagerOrchestrator.run_once` — джоба `auto_manager_tick` в `utils/shift_scheduler.py`
(каждые 2 минуты), работает при `enabled` и внутри окна (`config.is_window_active`;
`start == end` — круглосуточно). Две очереди с keyset-курсорами `(created_at, request_number)`:
- **main** — «В работе» без `executor_id` с групповым назначением → `SYSTEM_AUTO_PROMOTE`
  на дежурного;
- **residual** — «Новая» без назначения (немаппированные категории, сбои dispatch) →
  `SYSTEM_DISPATCH_ASSIGN` (исполнитель или группа); резерву гарантировано
  `max(1, limit // 4)` слотов.

Cooldown неудачных попыток 15 минут; менеджеров уведомляет с дедупом. Режим ИИ-менеджера
поверх авто-менеджера — [AI_MANAGER.md](./AI_MANAGER.md).

---

## 9. Связь с доменом «Заявки»

| Механизм | Кто | Как меняет заявку |
|----------|-----|-------------------|
| Назначение новой заявки | `services/dispatch.py` | `SYSTEM_DISPATCH_ASSIGN` / `ASSIGN_GROUP` |
| Ночная очередь | `services/auto_manager/orchestrator.py` | `SYSTEM_AUTO_PROMOTE` / `SYSTEM_DISPATCH_ASSIGN` |
| Перенос заявок при передаче/reassign смены | `ShiftTransferService._move_active_requests` / `_move_active_requests_web` (`api/shifts/service/web_transfers.py`) | `AssignmentService` / `AsyncAssignmentService.reassign_executor` |
| Переброска заявок при soft-delete исполнителя | `soft_delete_employee` (`api/shifts/service/employees.py`) | `AsyncAssignmentService.reassign_executor` |

Набор «активных» статусов для переноса — `{В работе, Закуп, Уточнение}`
(`REASSIGN_MOVE_STATUSES`, `api/shifts/service/web_transfers.py`); для подсчёта активной
нагрузки — расширенный `ACTIVE_REQUEST_STATUSES` (`api/shifts/service/employees.py`).
Статусная модель заявок и workflow — [REQUESTS.md](./REQUESTS.md).

---

## 10. API-эндпоинты (сводно)

Менеджерские эндпоинты — пакет `api/shifts/router/`, гейт `require_action("shifts.manage")`; исполнительские (`/executor/shifts/*`) — `api/shifts/executor_router.py`, гейт `require_action("shifts.own")`. Права — [RBAC.md](./RBAC.md).

| Метод | Путь | Действие |
|-------|------|----------|
| GET | `/employees`, `/employees/{id}` | Список/карточка сотрудника со сменами; `?for_category=` — только исполнители под категорию заявки; `?for_specializations=` — только подходящие под CSV-требование шаблона смены (оба — канон-предикат, джокер `universal`) — ими кормятся дропдауны назначения и модалка «Создать смену из шаблона» |
| POST | `/employees`, `/employees/invite` | Создание сотрудника / инвайт-токен |
| PATCH | `/employees/{id}/{approve,reject,block,unblock,delete}` | Управление статусом/верификацией/soft-delete |
| GET | `` (list), `/{id}`, `/schedule`, `/stats` | Смены: список/карточка/расписание (overlap-фильтр)/дашборд-статистика |
| POST | `` (create), `/{id}/reassign`, `/{id}/end` | Создать / reassign (REG-02) / завершить смену |
| PATCH | `/{id}` | Правка смены (переход статуса + контент; `user_id` запрещён) |
| DELETE | `/{id}` | Удалить (только `planned`) |
| GET/POST/PATCH/DELETE | `/templates*` | CRUD шаблонов (soft-delete) |
| POST | `/from-template` | Создать смены из шаблона на дату |
| GET | `/transfers` | Активные передачи (pending/assigned) |
| POST | `/transfers/{id}/handle` | Менеджер: approve/reject/cancel передачи |

Realtime: мутации публикуют события через `publish_shift_event` / `publish_request_event` (Redis pub/sub): `shift.created/updated/ended`, `transfer.updated`, `request.updated`.

---

## 11. Handlers бота (`handlers/shift_management/`)

Пакет (split AUD3-06), все submodules регистрируются на общий `router` (`_router.py`). Группы (`__init__.py`):

| Модуль | Ответственность |
|--------|-----------------|
| `auto_planning.py` | Команда `/shifts`, автопланирование неделя/месяц/завтра (с подтверждениями) |
| `manual_planning.py` | Ручное создание смен из шаблона, выбор даты, недельное планирование |
| `schedule.py` | Просмотр расписания (день/неделя/месяц), reassign исполнителя из расписания |
| `templates_a.py` / `templates_b.py` | CRUD шаблонов: базовые поля / специализации и удаление |
| `assignment_a.py` / `assignment_b.py` | AI-назначение, bulk-назначение, анализ/перераспределение нагрузки, конфликты |
| `analytics.py` | Аналитика смен, прогноз нагрузки, рекомендации оптимизации |
| `shared.py` | Кросс-модульные хелперы, `_db_scope`, локализация специализаций |

---

## 12. Наблюдения и рекомендации

1. **Два разных подбора.** `ScoringEngine` ставит исполнителя на смену (6 факторов), а заявки назначает `rule_engine.select_executor` (дежурный нужной специализации с наименьшей нагрузкой). Это разные алгоритмы — не путать при доработке.
2. **Заглушки в скоринге.** `preference` и `geographic` факторы `ScoringEngine` захардкожены в 0.5 (суммарный вес 0.15). Требует решения владельца продукта: реализовывать или убрать из весов.
3. **Расхождение статусной модели** между кодом (`utils/constants.py`) и архивным продуктовым обзором `docs/Archive/2026-09-23-root-reports/shifts.md` (`in_transition` и статусы заявок-при-передаче отсутствуют в коде). Данная тех-версия — источник истины.
4. **Naive vs aware datetime (AUD3-11).** В `reassign_on_absence` отмечена хрупкость сравнения `planned_start_time` (tz-aware) с `datetime.now()` (`services/shift_assignment_service/service.py`) — проверить вручную при работе с TZ.

---

*Документ отражает код после ARC-03, ARC-04 и BUG-148. При изменении классов и методов — обновить таблицы §6.3 и §9.*
