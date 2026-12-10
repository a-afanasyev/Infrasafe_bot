# Учёт материалов («Материалы v2»)

План и решения → `docs/superpowers/plans/2026-12-09-materials-accounting-v2-plan.md` (design рядом).
Здесь — как устроено в коде и что важно при эксплуатации.

## Части

| Где | Что |
|-----|-----|
| `accounting_service/` | Отдельный сервис учёта (FastAPI sync, БД `uk_accounting`): справочники, партии FIFO, проводки, приход, списание, сторно. Ядро не вызывает. |
| `uk_management_bot/api/accounting/` | Прокси `/api/v2/accounting`: права `accounting.*`, тела команд собирает прокси. |
| `uk_management_bot/services/request_materials/` | Материалы заявки: черновик мастера (`lines`), протокол проведения (`posting`), применение в раннере (`close`). |
| `uk_management_bot/api/requests/materials.py` | `GET/POST/DELETE /api/v2/requests/{n}/materials`, `GET/PUT /cost-bearer`. |
| alembic 042 / 043 | Роли учёта; `request_material_lines`, `material_postings`, `requests.cost_bearer`. |
| Фронт | TWA мастера/жителя `twa/components/MaterialsCard.tsx`; дашборд `pages/accounting/`, блок в карточке `components/accounting/RequestAccountingBlock.tsx`. |

## Режимы

`ACCOUNTING_MODE` у app и api: `off` — префикс `/api/v2/accounting` и правки материалов отвечают 404;
`prepare` — справочники и чтение, без операций со складом; `live` — всё. Фронт: build-arg
`VITE_ACCOUNTING_ENABLED` (пусто = раздел скрыт).

## Проведение по заявке (design 2.1)

1. «Готово» мастера (`executor_completion`) или «Выполнена» в канбане (`posting.with_posting`, после сухого
   прогона канона): `prepare` — posting `prepared`, неизменный снимок строк и заявки, строки → `posting`.
2. `POST /issues/post` в сервис, ключ = `posting_id` (идемпотентно). Ответ → `posted_external`;
   отказ → `failed`, строки снова `draft`; сеть/5xx → остаётся `prepared`.
3. Раннер в транзакции смены статуса: DomainOp `close_material_draft` → строки `posted`/`unresolved`,
   posting `applied`, внутренний комментарий. Непроведённый материал из справочника — отказ
   `materials_not_posted` (бот и прочие пути без протокола); «без выезда» — черновик `rejected`.

Доведение — цикл в lifespan API (только при `live`, раз в 5 мин):
- `prepared`, последняя отправка (`sent_at`) старше 15 мин → спросить сервис: было → `posted_external`, нет → `failed`;
- `posted_external` старше 30 мин (заявка так и не закрылась) → сторно в сервисе, `reversing` → `reversed`,
  строки в черновик с новыми `line_id` (у сторнированного списания `source_line_id` в сервисе остаётся занят).

## Правила

- Цены и суммы — только учётным ролям (R4). Мастеру и жителю — `*Public`-схемы и `MaterialLinePublic`;
  отказ сервиса наружу — `PostingRefused.public_detail()` (code, material_id, available).
- Пока posting открыт, черновик и «за чей счёт» не меняются (`posting_in_progress`); после списания плательщик
  зафиксирован (`cost_bearer_locked`).
- Свободный остаток мастера = склад − черновики других заявок «В работе»/«Закуп» (черновик отменённой не держит);
  брони нет, окончательная проверка — при проведении.
- Разбор «нет в справочнике» (панель → «Разбор», `accounting.issues.resolve`): сопоставить с материалом — списание
  датой выполнения заявки, ключ `uuid5(line_id)`; «из старых запасов» — без списания (И10); отклонить. Перед любым
  решением сервис спрашивается по ключу строки: списание, чей ответ потерялся, подтягивается (`already_resolved`).
  Каждое решение — внутренний комментарий в истории заявки.
- Списание без заявки (панель → «Без заявки»): `client_key` формы от содержимого — повтор того же не спишет дважды.
- Обрезки (Р29): мастер в TWA — материал, количество, обязательное фото (`materials_photo`, канал REPORTS) →
  `waste_pending`, остаток не меняется; панель → «Обрезки» (`accounting.waste.decide`): списать в отходы
  (операция `waste`, ключ `uuid5(line_id)`, дата — день решения) или отклонить. Фото обрезка — только через
  `/accounting/waste/{id}/photo`: в галерею заявки и `/media/{id}/file` не попадает. Проведённый обрезок тоже
  фиксирует «за чей счёт».

## Включение на площадке

1. Doppler: `ACCOUNTING_SERVICE_TOKEN` (≥32), секреты БД `uk_accounting`; разово `accounting_service/provision.sql`.
2. Overlay `docker-compose.accounting.yml`, `accounting-migrate` до `accounting-api`; alembic 042–043 ядра.
3. Заявить `/api/v2/accounting` в edge-allowlist обеих площадок.
4. `ACCOUNTING_MODE=prepare` → справочники и вводные остатки → `live` + `VITE_ACCOUNTING_ENABLED=true`.

## Известные ограничения (отложено)

- Приход без ключа идемпотентности (двойной клик = два прихода; сторно вручную).
- id фото накладной/списания сервис не сверяет с владельцем медиа.
- Бот мастера (2.5) материалов не знает: закрытие из бота с черновиком справочника → `materials_not_posted`.
- Сторно списания из карточки меняет только сервис: строка ядра остаётся `posted`, житель видит её как списанную.
- Автосторно доведения — только `logger.warning`, сигнала менеджеру нет. Ответ сервиса не по контракту → доведение
  не знает id списаний и «сторнирует» пустой список (сверять по `posting_id` через сервис).
- Переход `live` → `prepare`/`off` при открытых posting: доведение останавливается, их довести до переключения.
- Очередь разбора показывает первые 200 позиций; дата в панели — по часам браузера (сервер сверяет с бизнес-датой).
- Не сделано из плана этапа 2: фото материалов (N2).
- Лимит размера тела multipart — на edge (`client_max_body_size`), в API чтение обрывается на 8 МиБ.
