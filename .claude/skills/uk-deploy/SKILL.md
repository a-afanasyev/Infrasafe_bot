---
name: uk-deploy
description: Use when deploying UK Management System to prod, running Alembic migrations, rotating role passwords, bootstrapping/rotating Doppler secrets, or troubleshooting alembic/preflight/role-ownership/Doppler issues on profk.uz or infrasafe.uz. Covers the post-PR-7 least-privilege role setup, the ARCH-106 Phase 1 Doppler secret cutover, and the mandatory migrate-before-up deploy sequence.
---

# UK deploy & migrations runbook

История Alembic сжата в baseline `001` + seed `002` (PRC-05, 2026-07-10); оба прода на `alembic @003`. CI-дрейф-гейт: `alembic upgrade head` + `alembic check`.

## PR-7 (F-01) — раскатан на оба прода 2026-07-15

`uk_bot`/`profk_bot` больше НЕ владелец схемы — owner теперь `uk_migration_owner` (NOLOGIN). Runtime-контейнеры используют выделенные `uk_bot_runtime`/`uk_api_runtime`/`uk_access_runtime` (только DML через `uk_app_rw`/`access_app_rw`, credentials в `.secrets/roles/.env.<role>`, НЕ в общем `.env`).

`scripts/entrypoint-api.sh`/`entrypoint-access.sh` больше НЕ гоняют `alembic upgrade head` — только read-only preflight (`uk_management_bot/dbops/db_preflight.py`, сверяет `alembic_version` с зашитым в образ `EXPECTED_ALEMBIC_HEAD`).

## ARCH-106 — Doppler cutover (секреты приложения)

`app`/`api`/`access-api`/`migrate`/`resource-api`/`resource-worker` (Phase 1) и `media-service` (Phase 2) получают секреты (`BOT_TOKEN`, `ADMIN_PASSWORD`, `JWT_SECRET`, `INVITE_SECRET`, `ACCESS_*`, `MEDIA_*`, `REDIS_PASSWORD`, `RESOURCE_*` и т.п.) из Doppler через `doppler run --`, не из `.env`. Статус и verifier-итог — `docs/audit/2026-05-20-backlog.md`, запись ARCH-106.

**Ревизия `.env` после cutover (A10-HOST-01, аудит #10).** `app`/`api`/`access-api`/`group-intake-bot` по-прежнему грузят `env_file: .env`, поэтому ЛЮБОЙ ключ, оставшийся в `.env` на хосте, попадает в окружение этих контейнеров. На обоих продах там лежал `POSTGRES_PASSWORD` суперпользователя (и `DATABASE_URL`) — то есть RCE в приложении давала superuser PostgreSQL в обход PR-7. Проверка при каждом деплое: `grep -cE '^(POSTGRES_PASSWORD|DATABASE_URL)=' .env` → `0` и `docker inspect uk-management-api --format '{{range .Config.Env}}{{println .}}{{end}}' | grep -c '^POSTGRES_PASSWORD='` → `0`. Нашлось — удалить строки и `up -d --no-deps --force-recreate` затронутые сервисы; пароль postgres живёт только в `.env.postgres`.

**Осознанные carve-out'ы** (НЕ в Doppler, так задумано): `.env.postgres` + `.secrets/roles/.env.<role>` — PR-7 provision-механизм со своим lifecycle (генерация на хосте, никогда не проходят через транскрипт); `INFRASAFE_WEBHOOK_URL`/`ENABLED` — не секреты; `DOPPLER_*` — служебные имена CLI; локальные dev-`.env`.

**Динамические `ACCESS_DEVICE_SECRET__<ref>`** (per-device override HMAC, `access_control/services/device_auth.py`): на проде не используются — секрет устройства выводится детерминированно из `ACCESS_DEVICE_HMAC_SEED` (он в Doppler). Прокинуть их «автоматически» невозможно: `doppler run` кладёт значения в окружение compose-процесса, а контейнер получает только перечисленные в `environment:` имена — динамическое имя туда не попадёт. Если override понадобится: положить ключ в Doppler И добавить ЯВНУЮ строку `- ACCESS_DEVICE_SECRET__<ref>=${ACCESS_DEVICE_SECRET__<ref>:-}` в `environment:` у `access-api`, затем деплой.

### Имена в Doppler ≠ имена в контейнере (media)

media-service исторически использует общие имена (`SECRET_KEY`, `DATABASE_URL`), поэтому в плоском Doppler-конфиге они живут с префиксом, а compose делает mapping:

| В Doppler | В контейнере media |
|---|---|
| `MEDIA_BOT_TOKEN` | `TELEGRAM_BOT_TOKEN` |
| `MEDIA_SECRET_KEY` | `SECRET_KEY` |
| `MEDIA_API_KEYS` | `MEDIA_API_KEYS` |
| `MEDIA_DATABASE_URL` | `DATABASE_URL` (полный URI целиком) |

**Правило клиентских ключей**: `MEDIA_API_KEY` обязателен и обязан входить в список `MEDIA_API_KEYS` (access-api требует именно его — `access_control/integrations/media.py`); `MEDIA_SERVICE_API_KEY` опционален, но если задан — тоже обязан входить в список (основной api предпочитает его, fallback на `MEDIA_API_KEY`).

### Bootstrap Doppler CLI на хосте (один раз на хост)

Service token (НЕ personal login), scoped на `--project uk-management --config <profk|infrasafe>`, создаётся в Doppler-дашборде (Project → Access → Service Tokens). Из реального deploy-каталога (`/opt/uk` на profk, `~/uk` на infrasafe):

```bash
read -rs DOPPLER_TOKEN   # вставить service-токен, Enter (ввод скрыт)
printf '%s\n' "$DOPPLER_TOKEN" | doppler configure set token --scope "$(pwd)"
unset DOPPLER_TOKEN
doppler run --project uk-management --config <profk|infrasafe> -- true && echo "doppler bootstrap OK"
```

### Рутинный деплой (после bootstrap)

**Единственный источник истины по набору compose-файлов — эта таблица** (A9-P1-3). RUNBOOK, PAYMENT_CONTROL и прочие документы ссылаются сюда и свои списки `-f` не ведут. КАЖДАЯ compose-команда на хосте (build/run/up/logs/ps/config) — с полным набором своей площадки, в указанном порядке, через `doppler run --`.

| Площадка | Doppler `--config` | `COMPOSE` (порядок важен) | Почему | Registry-режим (A9-P2-20, opt-in): к `COMPOSE` дописать последним |
|---|---|---|---|---|
| profk.uz | `profk` | `-f docker-compose.yml -f docker-compose.profk.yml -f docker-compose.payments.yml -f docker-compose.accounting.yml` | profk-override (в т.ч. media-service); **payments включён на profk с 2026-09-06** — без третьего `-f` пересоздание `api` молча снимает `PAYMENT_SERVICE_URL/TOKEN`, раздел «Контроль платежей» отвечает 404/503; **учёт материалов («Материалы v2») включён на обеих площадках с 2026-12-10/11** — без `accounting.yml` пересоздание `api` молча снимает `ACCOUNTING_SERVICE_URL/TOKEN`, а compose называет `uk-accounting-api` сиротой (так и случилось 2026-12-11) | `-f docker-compose.registry.profk.yml` |
| infrasafe.uz (105) | `infrasafe` | `-f docker-compose.yml -f docker-compose.media.yml -f docker-compose.infrasafe.yml -f docker-compose.accounting.yml` | media overlay + сетевой `infrasafe.yml` (БД только в `uk-internal`, с 2026-11-07); payments на 105 не поднят (нет секретов и флага); **учёт материалов («Материалы v2») включён на обеих площадках с 2026-12-10/11** — без `accounting.yml` пересоздание `api` молча снимает `ACCOUNTING_SERVICE_URL/TOKEN`, а compose называет `uk-accounting-api` сиротой (так и случилось 2026-12-11) | `-f docker-compose.registry.infrasafe.yml` |

**С 2026-12-08 рутинная выкатка `main` — сценарием `scripts/deploy-host.sh` (A13-04)**, на хосте из deploy-каталога: `nohup bash scripts/deploy-host.sh <profk|infrasafe> <sha> [--with-migrations] [--frontend-only] [--check] > ~/deploy-<метка>.log 2>&1 &`. Он выкатывает ровно `<sha>` (`git merge --ff-only`, не `git pull`), останавливается до изменений, если чекаут не на `main`/грязный, идёт чужой compose, **запущен сервис проекта вне набора `-f`** (overlay, о котором сценарий не знает), схема БД ≠ ожидаемой образом api или в выкатке миграции (основной БД или `uk_accounting`) без `--with-migrations`; если менялся `accounting_service/`, пересобирает и мигрирует сервис учёта до `api`; в итоге предупреждает, если у `api` пропали переменные окружения; перед миграцией снимает дамп БД, шифрует его `age` ключом `PEER_AGE_RECIPIENT` из `backup.conf` хоста (права 600) и удаляет дампы старше 30 дней; ставит метки отката `:pre-<HEAD>` и печатает в лог процедуру отката (сам её не выполняет). `--check` — только предполётные проверки. Наборы `-f` в сценарии держит тот же гейт. Команды ниже — ручной путь и справка.

Если на площадке включают/выключают overlay — сначала правится эта таблица, потом деплой. Гейт `uk_management_bot/tests/test_deploy_runbook_compose_ssot.py` держит: каждый overlay `docker-compose.*.yml` репо упомянут в этой таблице, а в документах деплоя нет profk-команды без payments и команды любой площадки без `accounting.yml`.

На infrasafe/105 все четыре `-f` обязательны в КАЖДОЙ команде: `docker-compose.media.yml` подключает media-service, `docker-compose.accounting.yml` — сервис учёта и его переменные у api, `docker-compose.infrasafe.yml` разводит сети (A11 HOST-11-05: БД, бот, media, resource-worker, tools-джобы — только `uk-internal`; edge InfraSafe в `uk-network` до БД не достаёт). ⚠️ Без `infrasafe.yml` пересоздание вернёт сервис в одну `uk-network`, и api/бот/media потеряют БД (healthcheck `--wait` упадёт). obs-экспортёры (`~/obs/compose.yml`) подключены к `uk-internal` как external.

**Разовый переход 105 на `uk-internal` (2026-11-07, PR #714) — порядок обязателен:** сначала БД, потом клиенты. Наоборот бот/media (только `uk-internal`) поднимутся без БД и `--wait` упадёт; media — до app, иначе бот стартует с «Media Service: Name or service not known».
```bash
export DEPLOY_UID=$(id -u) DEPLOY_GID=$(id -g); C="docker compose -f docker-compose.yml -f docker-compose.media.yml -f docker-compose.infrasafe.yml -f docker-compose.accounting.yml"
doppler run --project uk-management --config infrasafe -- $C up -d --no-deps --no-build --wait postgres redis resource-postgres
for s in api access-api media-service app resource-api resource-worker; do doppler run --project uk-management --config infrasafe -- $C up -d --no-deps --no-build --wait --wait-timeout 120 $s; done
# затем ~/obs/compose.yml: uk-экспортёры → external-сеть `uk-internal`, `docker compose up -d` трёх экспортёров
```

⚠️ **С 2026-07-31 (AUD6-P2-38) `docker-compose.profk.yml` — больше НЕ standalone, а ТОНКИЙ override поверх базового `docker-compose.yml`.** Ломает мышечную память деплоя: на profk теперь ТОЖЕ оба `-f` в КАЖДОЙ команде — `-f docker-compose.yml -f docker-compose.profk.yml -f docker-compose.payments.yml -f docker-compose.accounting.yml` (порядок важен, базовый первым). Одиночный `-f docker-compose.profk.yml` теперь = битый конфиг (в override нет build/образов большинства сервисов) — compose упадёт, а не поднимет урезанный стек.

```bash
export DEPLOY_UID=$(id -u) DEPLOY_GID=$(id -g)
# infrasafe/105 (COMPOSE=«-f docker-compose.yml -f docker-compose.media.yml -f docker-compose.infrasafe.yml -f docker-compose.accounting.yml»):
doppler run --project uk-management --config infrasafe -- docker compose -f docker-compose.yml -f docker-compose.media.yml -f docker-compose.infrasafe.yml -f docker-compose.accounting.yml build api access-api app migrate
doppler run --project uk-management --config infrasafe -- docker compose -f docker-compose.yml -f docker-compose.media.yml -f docker-compose.infrasafe.yml -f docker-compose.accounting.yml run --rm --no-deps --name uk-migrate migrate
doppler run --project uk-management --config infrasafe -- docker compose -f docker-compose.yml -f docker-compose.media.yml -f docker-compose.infrasafe.yml -f docker-compose.accounting.yml up -d --no-deps --wait --wait-timeout 120 api
doppler run --project uk-management --config infrasafe -- docker compose -f docker-compose.yml -f docker-compose.media.yml -f docker-compose.infrasafe.yml -f docker-compose.accounting.yml up -d --no-deps --wait --wait-timeout 120 access-api
doppler run --project uk-management --config infrasafe -- docker compose -f docker-compose.yml -f docker-compose.media.yml -f docker-compose.infrasafe.yml -f docker-compose.accounting.yml up -d --no-deps --wait --wait-timeout 120 app

# profk (те же шаги, COMPOSE=«-f docker-compose.yml -f docker-compose.profk.yml -f docker-compose.payments.yml -f docker-compose.accounting.yml», --config profk):
doppler run --project uk-management --config profk -- docker compose -f docker-compose.yml -f docker-compose.profk.yml -f docker-compose.payments.yml -f docker-compose.accounting.yml build api access-api app migrate
doppler run --project uk-management --config profk -- docker compose -f docker-compose.yml -f docker-compose.profk.yml -f docker-compose.payments.yml -f docker-compose.accounting.yml run --rm --no-deps --name uk-migrate migrate
doppler run --project uk-management --config profk -- docker compose -f docker-compose.yml -f docker-compose.profk.yml -f docker-compose.payments.yml -f docker-compose.accounting.yml up -d --no-deps --wait --wait-timeout 120 api
doppler run --project uk-management --config profk -- docker compose -f docker-compose.yml -f docker-compose.profk.yml -f docker-compose.payments.yml -f docker-compose.accounting.yml up -d --no-deps --wait --wait-timeout 120 access-api
doppler run --project uk-management --config profk -- docker compose -f docker-compose.yml -f docker-compose.profk.yml -f docker-compose.payments.yml -f docker-compose.accounting.yml up -d --no-deps --wait --wait-timeout 120 app
```

⚠️ **Грабли раскатки 2026-09-23 (обе площадки):**
- `resource-migrate` без `--no-deps` пересоздал `uk-resource-postgres` на 105 — после digest-пинов (A9-P3-26) конфиг stateful-сервисов отличается от запущенного, и любая команда БЕЗ `--no-deps` их пересоздаёт (данные в томе целы, но это незапланированный рестарт БД). `--no-deps` — на КАЖДОЙ `run`/`up`, включая one-shot миграции.
- Раскатка скриптом через `ssh host 'bash -l -s' < script.sh`: `docker compose run` читает stdin и «съедает» остаток скрипта — после `migrate` ничего не выполнится (схема уже новая, контейнеры старые). В скриптах — `run -T … </dev/null`.
- `doppler` на хостах лежит в `~/.local/bin` — в неинтерактивном `ssh host '…'` его нет в PATH (exit 127): `bash -l` или полный путь `~/.local/bin/doppler`.

⚠️ **Грабли ремедиации аудита #11 (2026-11-05/06):**
- **Предполётная проверка news-watch (с релиза A11-CODE-01), рекомендуемая:** после `build`, до `up` —
  `doppler run … docker compose $COMPOSE run --rm --no-deps -T --entrypoint python api -m uk_management_bot.services.news_watch.config --check-stored </dev/null`.
  Лимиты A11 (источники ≤ 30, слова ≤ 100, слово ≥ 3 символов) действуют только при ЗАПИСИ: старый конфиг продолжит читаться и работать как есть. Ненулевой код значит одно — следующее сохранение страницы «Отключения» получит 422, пока владелец не поправит лишнее (сообщить ему до выкатки).
- Service token Doppler на хостах — **только чтение**: `doppler secrets set` на хосте падает «you must provide a token». Секреты меняются с машины владельца (`doppler secrets set … -p uk-management -c <profk|infrasafe> >/dev/null` — CLI печатает значения, вывод глушить), на хосте — только `doppler run` + пересоздание потребителей.
- Файлы секретов alloy (`~/obs/secrets/*`) смонтированы в контейнер **по одному файлу**: удалить и создать заново = контейнер продолжит видеть старый inode. Писать на месте: `chmod 600 F; doppler run … -- sh -c 'printf %s "$VAR" > "$0"' F; chmod 400 F`.
- InfraSafe на 105: `docker compose -f docker-compose.unified.yml up --no-build app` падает «No such image: infrasafe-app:latest», если тег потерялся (образ висит только по ID). Перед `up` — `docker image inspect infrasafe-app:latest` и при отсутствии `docker tag $(docker inspect infrasafe-app-1 --format '{{.Image}}') infrasafe-app:latest`.

`migrate`-шаг ОБЯЗАТЕЛЕН перед каждым `up` — иначе preflight уронит контейнер `exit 1` при малейшем schema drift. `--no-deps` — обязателен на каждой команде: без него Compose вправе (пере)создать `postgres`/`redis`/`resource-postgres` (stateful, не в routine-деплое). `redis`/`resource-postgres` в этот routine НЕ входят никогда — их ротация отдельная координированная процедура. ⚠️ После очистки `.env` ЛЮБАЯ compose-команда на прод-хосте без `doppler run --` падает на `:?`-интерполяции — это желаемый fail-fast, не чинить возвратом секретов в `.env`.

⚠️ **`migrate` без пересборки ВСЕХ ТРЁХ runtime-образов (`api`, `access-api`, `app`) = отложенная петля рестартов.** В каждый образ на сборке зашит `EXPECTED_ALEMBIC_HEAD`; read-only preflight сравнивает его со схемой БД строго. Прогнали `migrate`, пересобрали не всех — не пересобранный сервис переживёт текущий `up` (контейнер не пересоздавался), но упадёт в вечный restart-loop при СЛЕДУЮЩЕМ up/ребуте хоста, когда его старый образ встретит новую схему. Ровно так access-api на 105 крутился в петле двое суток (24–26.07.2026: migrate до 006 прогнали, access-api остался с зашитой 005). Поэтому `build api access-api app migrate` — всегда все четыре, даже если «менялся только бот».

### Последний шаг раскатки — annotated-тег (AUD3-38 / AUD5-PRAC-3, с 2026-07-27)

После успешной раскатки и прод-проверки — локально, из чекаута:

```bash
scripts/tag-deploy.sh <profk|infrasafe> --push     # тег на HEAD, который уехал
```

Имя `<host>-YYYY-MM-DD` (вторая раскатка за день → `.2`), тело — коммиты от
предыдущего тега этого хоста. Дата берётся у коммита, а не «сегодня».

Зачем: деплой здесь — `git pull` на хосте, поэтому без тега «что в проде» и «с чего
откатываться» существуют только как HEAD рабочей копии на машине, и проверяются
через ssh. Тег ставится **после** проверки, а не вместо неё: тег на неработающей
раскатке хуже отсутствующего — он выглядит подтверждением.

### Registry-режим (A9-P2-20): прод тянет образы CI, а не собирает их на хосте

**Статус: opt-in, по умолчанию ВЫКЛЮЧЕН.** Пока в `COMPOSE` площадки нет последнего `-f docker-compose.registry.<площадка>.yml` (правая колонка таблицы выше), деплой идёт по командам выше, со сборкой на хосте. Эта сборка остаётся штатным fallback'ом, пока владелец не переключит обе площадки.

**Откуда берутся образы.** На каждый push в `main` job `images-build` (`.github/workflows/ci.yml`) публикует кандидатов `ghcr.io/a-afanasyev/<образ>:ci-<полный SHA>`. Job `images-promote` ставит на них тег `sha-<полный SHA>` (и плавающий `main`), когда на этом коммите зелёные ВСЕ остальные job'ы `ci.yml`. Пересборки нет, прод получает тот же манифест. Тег `sha-<SHA>` пишется один раз. При повторном прогоне CI с тем же digest promote ничего не делает. Если digest другой, promote падает и не трогает ни `sha-`, ни `:main` этого образа. В `needs` входят и тесты payment_control (`payment-tests`, `payment-migration-drift`). Образов восемь: `uk-bot` (app, group-intake-bot), `uk-api` (api, migrate), `uk-access-api`, `uk-media-service` (media-service, media-migrate), `uk-resource-api` (resource-migrate/api/worker), `uk-payment-control` (payment-migrate/api) и `uk-frontend-profk` / `uk-frontend-infrasafe`. Платформа — только `linux/amd64`. Сервиса учёта материалов (`accounting-api`/`accounting-migrate`) среди них нет: registry-overlay его не трогает, в registry-режиме он по-прежнему собирается на хосте.

**Связь тегов:** тег раскатки `<host>-YYYY-MM-DD` → коммит X → образы `sha-X`. `UK_IMAGE_SHA` на хосте = `git rev-parse HEAD` рабочей копии, то есть compose-файлы и образы всегда из одного коммита. `:main` — только для ручного dry-run, для деплоя его не использовать. Коммиты вне `main` в GHCR не попадают, поэтому их можно раскатать только host-сборкой.

⚠️ **Флаги фронта в registry-режиме берутся из репо, а не из `.env` хоста.** Vite вшивает `VITE_*` в бандл при сборке, поэтому образ фронта у каждой площадки свой, а флаги лежат в `deploy/frontend-flags/<profk|infrasafe>.args`. Включить или выключить раздел — это PR с правкой этого файла, а не правка `.env` хоста. Строки `VITE_*` в `.env` хоста влияют только на host-сборку (fallback), поэтому держите их равными файлу, пока fallback жив.

**Разово на хост, до первого registry-деплоя (выполняет владелец):**
1. Доступ к GHCR. По умолчанию пакеты, опубликованные из workflow, приватные. Есть два варианта:
   - **A (публичные пакеты, на хосте не нужны креды):** GitHub → Packages → для каждого из 8 пакетов `uk-*` → Package settings → Change visibility → Public. Секретов в образах нет: `.env` в CI-чекауте отсутствует, а `VITE_*` — публичные флаги бандла. Но любой сможет скачать собранные образы (python-код, бандл фронта, зависимости). Код и так лежит в публичном репо, но открыть готовые артефакты — отдельное решение владельца по IP. Если сомневаетесь — вариант B.
   - **B (оставить приватными):** classic PAT с `read:packages` в `~/.uk/ghcr-token` (chmod 600, вне репо), затем `docker login ghcr.io -u a-afanasyev --password-stdin < ~/.uk/ghcr-token`. Если deploy-аккаунт хоста уже залогинен в `ghcr.io` под `a-afanasyev` ради `infrasafe-app` (R2-15 Infrasafe), тот же PAT читает и `uk-*`. Проверка: `docker pull ghcr.io/a-afanasyev/uk-api:main`.
   - В обоих вариантах пакеты должны быть связаны с этим репо (Package settings → Manage Actions access → репозиторий с ролью Write). Пакеты, созданные push'ем из этого workflow, связываются автоматически. Без Write `images-promote` упадёт на 403.
2. `uname -m` = `x86_64`: других платформ CI не собирает. `docker compose version` ≥ 2.24, иначе compose не поймёт merge-теги `!reset`/`!override` в overlay'ях. На 2026-09-23 на обоих хостах 5.3.1 / x86_64.
3. Сверить флаги фронта: `grep -E '^VITE_' .env` на хосте против `deploy/frontend-flags/<площадка>.args` в репо. Флаги несекретные, их можно печатать. Если есть расхождение, до переключения исправить `.args` PR'ом, иначе registry-фронт включит или выключит разделы.
4. Dry-run после первого зелёного `images-promote` на `main`: `docker pull ghcr.io/a-afanasyev/uk-api:sha-$(git rev-parse HEAD)` из обновлённой рабочей копии.

**Рутинный деплой в registry-режиме.** Порядок тот же, что при host-сборке (migrate до up, `--no-deps` везде). Вместо `build` здесь `pull` как префлайт: если образа нет (CI не закончился или упал), стоп ДО миграций, БД и контейнеры не тронуты.

```bash
# bash (в zsh нужен ${=COMPOSE}); COMPOSE = набор площадки + registry-overlay (обе колонки таблицы):
#   profk: COMPOSE="-f docker-compose.yml -f docker-compose.profk.yml -f docker-compose.payments.yml -f docker-compose.accounting.yml -f docker-compose.registry.profk.yml"
#   105:   COMPOSE="-f docker-compose.yml -f docker-compose.media.yml -f docker-compose.infrasafe.yml -f docker-compose.accounting.yml -f docker-compose.registry.infrasafe.yml"
: "${COMPOSE:?задайте COMPOSE своей площадки из таблицы SKILL — без него compose поднимет стек без overlay}"
git pull --ff-only
export UK_IMAGE_SHA=$(git rev-parse HEAD)          # ПОЛНЫЙ SHA; без него compose падает на :?
export DEPLOY_UID=$(id -u) DEPLOY_GID=$(id -g)
doppler run --project uk-management --config <profk|infrasafe> -- \
  docker compose $COMPOSE pull api access-api app migrate
doppler run --project uk-management --config <profk|infrasafe> -- \
  docker compose $COMPOSE run --rm --no-deps --name uk-migrate migrate
doppler run --project uk-management --config <profk|infrasafe> -- \
  docker compose $COMPOSE up -d --no-deps --wait --wait-timeout 120 api
doppler run --project uk-management --config <profk|infrasafe> -- \
  docker compose $COMPOSE up -d --no-deps --wait --wait-timeout 120 access-api
doppler run --project uk-management --config <profk|infrasafe> -- \
  docker compose $COMPOSE up -d --no-deps --wait --wait-timeout 120 app
```

Остальные сервисы раскатываются так же: `pull <сервисы>`, затем тот же one-shot migrate и `up` своей секции ниже. Для фронта это `pull frontend` + `up -d --no-deps frontend`. Для resource это `pull resource-migrate resource-api resource-worker`, потом `run --rm --no-deps resource-migrate` и `up`. Для media — `pull media-service`, для payments на profk — `pull payment-migrate payment-api`. `group-intake-bot` — с `--profile group-intake`. Команды `build` в этом режиме не нужны. Overlay снимает `build:` (`build: !reset null`), поэтому `docker compose build` по этим сервисам ничего не соберёт и не повесит GHCR-имя на host-сборку. Правило «migrate без пересборки всех трёх runtime-образов = петля рестартов» здесь выполняется само: `api`/`migrate` — один образ `uk-api:sha-X`, а `app`/`access-api` берутся из того же X.

`ps`/`logs`/`config` в этом режиме тоже требуют `UK_IMAGE_SHA` (`:?`). В новой ssh-сессии сначала `export UK_IMAGE_SHA=$(git rev-parse HEAD)`: HEAD рабочей копии = раскатанный коммит.

**Фиксация digest'ов раскатки.** Последний шаг, как и раньше, — тег, но с `UK_IMAGE_SHA`:

```bash
UK_IMAGE_SHA=<полный SHA раскатанного коммита> scripts/tag-deploy.sh <profk|infrasafe> <тот же SHA> --push
```

В тело annotated-тега добавляются строки `<образ>@sha256:…` для всех 8 образов (`docker buildx imagetools inspect … --format '{{.Manifest.Digest}}'`, нужен доступ к GHCR с машины, где ставится тег). Если `UK_IMAGE_SHA` не совпадает с коммитом тега или хотя бы один digest недоступен, тег не создаётся. Без `UK_IMAGE_SHA` скрипт работает как раньше. Сверить с хостом: `docker image inspect --format '{{index .RepoDigests 0}}' ghcr.io/a-afanasyev/uk-api:sha-<SHA>`.

**Откат.** Нужно вернуть и compose-файлы, и образы одного коммита: `git checkout <предыдущий тег площадки>`, затем `export UK_IMAGE_SHA=$(git rev-parse HEAD)`, затем `pull` + `up` тех же сервисов. Если между версиями была миграция, образ со старым `EXPECTED_ALEMBIC_HEAD` не пройдёт preflight. Сначала `alembic downgrade` по `docs/ROLLBACK.md`, потом `up`. Откат на коммит ДО мержа A9-P2-20 невозможен в registry-режиме: образов `sha-*` этой схемы для него нет. Такой откат делается host-сборкой (без registry-overlay). После отката вернуть рабочую копию на ветку: `git switch main`.

**Диск.** Сборки на хосте больше нет, build cache не растёт: `docker builder prune` освобождает старый. Старые `ghcr.io/a-afanasyev/uk-*` образы можно удалять, откат их перекачает из GHCR. Нельзя удалять образы, которые использует запущенный контейнер.

**Fallback (break-glass: GHCR/CI недоступны, нужен коммит вне main).** Убрать registry-overlay из `COMPOSE` и деплоить командами выше, со сборкой на хосте. Флаги фронта при этом снова берутся из `.env` хоста.

### resource-api / resource-worker — отдельный осознанный шаг (не в общей пачке)

**AUD6-P1-2 (с 2026-07-30): у resource-БД своя пара «владелец/раннтайм»** — зеркало PR-7 основной БД. `resource` (POSTGRES_USER, суперпользователь инстанса) — только миграции+seed через one-shot `resource-migrate`; сервисы ходят под `resource_app` (DML без DDL, пароль `RESOURCE_APP_PASSWORD` из Doppler). Из `entrypoint-api.sh` миграции убраны — старый «alembic на каждом старте api» больше не существует (A9-P3-26: сам опустевший entrypoint resource-образа удалён, uvicorn стартует прямо из CMD).

**Первая раскатка на хост (однократно, ДО up новых образов):**

```bash
# 1) завести RESOURCE_APP_PASSWORD в Doppler (оба конфига) — владелец, значения в чат не выводить
# 2) создать роль (идемпотентно; повтор = ротация пароля):
# bash (в zsh нужен ${=COMPOSE}); COMPOSE — строго из таблицы «Площадка → COMPOSE» в .claude/skills/uk-deploy/SKILL.md:
#   profk: COMPOSE="-f docker-compose.yml -f docker-compose.profk.yml -f docker-compose.payments.yml -f docker-compose.accounting.yml"
#   105:   COMPOSE="-f docker-compose.yml -f docker-compose.media.yml -f docker-compose.infrasafe.yml -f docker-compose.accounting.yml"
: "${COMPOSE:?задайте COMPOSE своей площадки из таблицы SKILL — без него compose поднимет стек без overlay}"
doppler run --project uk-management --config <profk|infrasafe> -- \
  docker compose $COMPOSE run --rm resource-provision-roles
```

**Рутинный деплой (порядок обязателен — migrate ДО up, как у core):**

```bash
# bash (в zsh нужен ${=COMPOSE}); COMPOSE — строго из таблицы «Площадка → COMPOSE» в .claude/skills/uk-deploy/SKILL.md:
#   profk: COMPOSE="-f docker-compose.yml -f docker-compose.profk.yml -f docker-compose.payments.yml -f docker-compose.accounting.yml"
#   105:   COMPOSE="-f docker-compose.yml -f docker-compose.media.yml -f docker-compose.infrasafe.yml -f docker-compose.accounting.yml"
: "${COMPOSE:?задайте COMPOSE своей площадки из таблицы SKILL — без него compose поднимет стек без overlay}"
doppler run --project uk-management --config <profk|infrasafe> -- \
  docker compose $COMPOSE build resource-api resource-worker resource-migrate
doppler run --project uk-management --config <profk|infrasafe> -- \
  docker compose $COMPOSE run --rm --no-deps resource-migrate
doppler run --project uk-management --config <profk|infrasafe> -- \
  docker compose $COMPOSE up -d --no-deps --wait --wait-timeout 120 resource-api resource-worker
```

Проверка least-privilege после раскатки: `CREATE TABLE` под `resource_app` в psql обязан дать `permission denied for schema public`; новые таблицы будущих миграций до-грантов не требуют (default privileges от роли `resource`).

`--no-deps` здесь критичен вдвойне: `resource-postgres` — stateful, Postgres игнорирует новый `POSTGRES_PASSWORD` при существующем volume, поэтому расхождение Doppler ↔ реальный пароль БД тихо ломает клиентов. Если `RESOURCE_*`-значения в Doppler менялись — перед `up` сверить равенство с работающим контейнером (printenv-паттерн, наружу только OK/FAIL):

```bash
doppler run --project uk-management --config <cfg> -- sh -c '
  for v in RESOURCE_SESSION_SECRET RESOURCE_SERVICE_TOKEN; do
    [ "$(docker exec uk-resource-api printenv "$v" 2>/dev/null)" = "$(printenv "$v")" ] \
      && echo "$v OK" || echo "$v FAIL — не деплоить, сначала выяснить какая сторона права"
  done
'
```

**Ротация секрета в Doppler не применяется сама** — только следующий `doppler run -- docker compose up -d <service>` подхватит новое значение (config-hash изменится, Compose пересоздаст контейнер).

### ⚠️ Одноразово перед Phase 2 rollout: выделенная DB-роль `uk_media_owner`

Шаг 0 (2026-07-21) показал: media на ОБОИХ хостах подключается к `uk_media` под ролью
основной БД (`profk_bot` на profk, `uk_bot` на infrasafe), и эти роли владеют 4 таблицами +
4 sequences в `uk_media`. Пароль этих ролей — в `.env.postgres` (PR-7 carve-out). Если
положить `MEDIA_DATABASE_URL` в Doppler под тем же паролем — источников истины станет два, и
ротация роли через `provision-roles` тихо сломает media. Поэтому перед cutover media
переводится на выделенную least-privilege роль, чей пароль живёт ТОЛЬКО в Doppler.

Выполнять на КАЖДОМ хосте под суперюзером (`docker exec -it uk-postgres psql -U uk_admin -d uk_media`).
`REASSIGN OWNED` НЕ использовать — он заденет глобальные объекты (основную БД роли); только
точечные `ALTER`:

```sql
-- проверить, не создана ли уже
SELECT rolname FROM pg_roles WHERE rolname='uk_media_owner';
CREATE ROLE uk_media_owner LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE;
\password uk_media_owner   -- пароль: openssl rand -hex 24; сгенерировать, вставить, СРАЗУ в Doppler как часть MEDIA_DATABASE_URL
ALTER DATABASE uk_media OWNER TO uk_media_owner;
GRANT ALL ON SCHEMA public TO uk_media_owner;   -- для create_all будущих таблиц
-- 4 таблицы + 4 sequences (индексы следуют за таблицей автоматически);
-- имена подставить из шага 0, здесь текущий набор media:
ALTER TABLE media_files, media_tags, media_channels, media_upload_sessions OWNER TO uk_media_owner;
ALTER SEQUENCE media_files_id_seq, media_tags_id_seq, media_channels_id_seq, media_upload_sessions_id_seq OWNER TO uk_media_owner;
```

Верификация под новой ролью:
`SELECT current_user;` → `uk_media_owner`; `CREATE TABLE _p(x int); DROP TABLE _p;` → успех;
`SELECT count(*) FROM media_files;` → работает. `MEDIA_DATABASE_URL` в Doppler указывает на
`uk_media_owner`, старая роль основной БД к `uk_media` больше не привязана.

### media-service — отдельный шаг (Phase 2)

Обновлять при изменении его кода/секретов. Migrate-шаг UK не нужен (у media свой lifecycle БД).

```bash
# profk:
doppler run --project uk-management --config profk -- docker compose -f docker-compose.yml -f docker-compose.profk.yml -f docker-compose.payments.yml -f docker-compose.accounting.yml build media-service
doppler run --project uk-management --config profk -- docker compose -f docker-compose.yml -f docker-compose.profk.yml -f docker-compose.payments.yml -f docker-compose.accounting.yml up -d --no-deps --wait --wait-timeout 120 media-service
# infrasafe/105 — оба -f:
doppler run --project uk-management --config infrasafe -- docker compose -f docker-compose.yml -f docker-compose.media.yml -f docker-compose.infrasafe.yml -f docker-compose.accounting.yml build media-service
doppler run --project uk-management --config infrasafe -- docker compose -f docker-compose.yml -f docker-compose.media.yml -f docker-compose.infrasafe.yml -f docker-compose.accounting.yml up -d --no-deps --wait --wait-timeout 120 media-service
```

⚠️ Изменили несекретную часть `media_service/.env` (каналы, `ALLOWED_ORIGINS`) — нужен `--force-recreate`: `env_file` не входит в config-hash, а `docker restart` вообще не перечитывает файл. `ALLOWED_FILE_TYPES` в этот файл НЕ добавлять — ломает старт.

Проверка секретов media (наружу только OK/FAIL; имена в Doppler с `MEDIA_`-префиксом — см. таблицу выше):

```bash
doppler run --project uk-management --config <cfg> -- sh -c '
  running=$(docker inspect -f "{{.State.Running}}" uk-media-service 2>/dev/null || echo absent)
  if [ "$running" = "true" ]; then
    for pair in "TELEGRAM_BOT_TOKEN MEDIA_BOT_TOKEN" "SECRET_KEY MEDIA_SECRET_KEY" \
                "MEDIA_API_KEYS MEDIA_API_KEYS" "DATABASE_URL MEDIA_DATABASE_URL"; do
      set -- $pair
      [ "$(docker exec uk-media-service printenv "$1" 2>/dev/null)" = "$(printenv "$2")" ] \
        && echo "$1 OK" || echo "$1 FAIL"
    done
  elif [ "$running" = "absent" ]; then echo "media runtime absent — equality skipped"
  else echo "=== STOP: контейнер media существует, но ОСТАНОВЛЕН — расследовать до деплоя ==="; fi
'
```

### group-intake-bot — выделенный бот Group Intake (за compose-профилем)

Заявки из ТГ-групп обслуживает ОТДЕЛЬНЫЙ бот (свой токен `GROUP_INTAKE_BOT_TOKEN`,
свой polling-процесс `group_intake_main.py`; прецедент asset-bot — один polling на
токен). Сервис за профилем `group-intake` — в рутинный `up` НЕ входит и без
`COMPOSE_PROFILES=group-intake` compose его не видит вовсе.

Первое включение на хосте:
1. BotFather: создать бота, `/setprivacy → Disable` (нужно читать все сообщения групп).
2. Doppler (оба конфига по необходимости): `GROUP_INTAKE_BOT_TOKEN`, `ANTHROPIC_API_KEY`,
   `GROUP_INTAKE_ENABLED=true` — через web-dashboard.
3. Несекретное в `.env` хоста: `COMPOSE_PROFILES=group-intake` (или передавать
   `--profile group-intake` в каждую команду).

Рутинное обновление (тот же образ, что у app — build app пересобирает и его базу):

```bash
doppler run --project uk-management --config <profk|infrasafe> -- \
  docker compose <оба -f> --profile group-intake build group-intake-bot
doppler run --project uk-management --config <profk|infrasafe> -- \
  docker compose <оба -f> --profile group-intake up -d --no-deps --wait --wait-timeout 120 group-intake-bot
```

Проверка: `docker logs uk-group-intake-bot --tail 20` — строка `Group Intake bot: @<username>`.
Fail-fast настроек: флаг без токена/ключа/Redis валит старт; токен == BOT_TOKEN — тоже
(два поллера на одном токене дерутся за getUpdates). Уведомления по созданным заявкам
уходят от ОСНОВНОГО бота (send-only инстанс внутри процесса) — это штатно.

### Первый менеджер на площадке — `/admin` (A9-P2-4, выключен в проде)

Команда бота `/admin` + общий `ADMIN_PASSWORD` делает ЛЮБОЙ аккаунт manager'ом, поэтому
она за флагом `ADMIN_COMMAND_ENABLED` (дефолт `false`; в Doppler и `.env` прода **не
задаётся**). При выключенном флаге `/admin` ведёт себя как неизвестная команда. Штатный
путь для менеджеров — инвайты и дашборд; `/admin` — только чтобы завести самого первого
менеджера на новой площадке (или вернуть доступ, если менеджеров не осталось):

```bash
# 1) разово поднять app с флагом (переменная окружения процесса compose, не Doppler):
ADMIN_COMMAND_ENABLED=true doppler run --project uk-management --config <profk|infrasafe> -- \
  docker compose <COMPOSE> up -d --no-deps --force-recreate app
# 2) в боте: /admin → пароль (сообщение с паролем бот удаляет сам); выдача пишется
#    в audit_logs (action=admin_command_role_grant), действующим менеджерам уходит уведомление
# 3) сразу вернуть как было — без переменной флаг снова false:
doppler run --project uk-management --config <profk|infrasafe> -- \
  docker compose <COMPOSE> up -d --no-deps --force-recreate app
docker exec uk-management-bot env | grep ADMIN_COMMAND_ENABLED   # ожидается =false
```

## Ротация партнёрских webhook-секретов (dual-secret, `*_NEXT`)

Секреты `INFRASAFE_WEBHOOK_SECRET` (исходящий, мы подписываем) и `UK_WEBHOOK_SECRET` (входящий, мы проверяем) разделены с InfraSafe — односторонняя смена рвёт живую интеграцию. Поэтому в коде есть grace-window механизм (`settings.py` §4.4/R-18): верификатор принимает OLD || NEW, подписант переключается флагом. Переменные проброшены только сервису `api` (там живут и `process_outbox`, и inbound-роутер).

1. Положить новое значение в Doppler как `INFRASAFE_WEBHOOK_SECRET_NEXT` (и/или `UK_WEBHOOK_SECRET_NEXT`) — **через web-dashboard, не CLI** (CLI печатает plaintext).
2. Деплой `api` рутинной процедурой → наш верификатор с этого момента принимает и старый, и новый входящий секрет.
3. Скоординироваться с InfraSafe: они добавляют новый секрет на своей стороне (их верификатор тоже принимает оба).
4. Флип подписанта: `INFRASAFE_USE_NEXT_SECRET=true` в Doppler → деплой `api`. Исходящие запросы подписываются новым секретом.
5. После подтверждения обеими сторонами: перенести значение `*_NEXT` в основной ключ, очистить `*_NEXT`, снять флаг `USE_NEXT` → деплой `api`. Окно закрыто.

Проверка проброса (значения не печатаются): `docker exec uk-management-api env | cut -d= -f1 | grep NEXT`.

## Ротация ключей media-service (`MEDIA_API_KEYS`, без простоя)

`media-service` принимает **любой** ключ из списка `MEDIA_API_KEYS` (через запятую). Клиенты шлют один ключ: `app`/`group-intake-bot`/`api` — `MEDIA_SERVICE_API_KEY` (fallback `MEDIA_API_KEY`), `access-api` — `MEDIA_API_KEY`. Ключи равноправны (по категориям не разграничены) — меняются все вместе.

1. Сгенерировать новый ключ и **дописать** его в `MEDIA_API_KEYS` в Doppler (через web-dashboard): `OLD,NEW`.
2. Деплой `media-service` → принимает оба ключа.
3. Переключить клиентов: `MEDIA_API_KEY` (и `MEDIA_SERVICE_API_KEY`, если задан) = `NEW` → деплой `app group-intake-bot api access-api`.
4. Проверить отсутствие 401 от media (`docker logs uk-management-api 2>&1 | grep -c "Media service rejected API key"` — ожидается 0 после переключения).
5. Убрать `OLD` из `MEDIA_API_KEYS` → деплой `media-service`.

Значения в логи/чат не выводить; проверка проброса — только имена: `docker exec uk-media-service env | cut -d= -f1 | grep MEDIA_API`.

## Ротация JWT_SECRET без force-logout (ARCH-107, dual-key через `kid`)

Раньше смена `JWT_SECRET` мгновенно разлогинивала все web/TWA-сессии. Теперь верификатор (`api/auth/service.py`, общий для `api` и `access-api`) принимает набор ключей {primary, next} — каждый токен несёт `kid` в заголовке, подписант (`api`) переключается флагом. Переменные `JWT_SECRET_NEXT`/`JWT_USE_NEXT_SECRET` проброшены **только `api` и `access-api`** (`app`/`migrate` JWT не верифицируют; их settings-валидация флага не увидит — это нормально).

1. Новое значение → Doppler как `JWT_SECRET_NEXT` — **через web-dashboard, не CLI**. Требования (fail-fast на старте): ≥32 символов, ≠ `JWT_SECRET`, ≠ `INVITE_SECRET`.
2. Деплой `api` + `access-api` рутинной процедурой → оба верификатора принимают оба ключа; подписант ещё на старом.
3. Флип: `JWT_USE_NEXT_SECRET=true` в Doppler → деплой `api`. Новые токены подписываются NEW (`kid: next`); старые продолжают проходить.
4. Grace-окно ≥ **1 часа** (самый долгоживущий JWT — access, 60 мин; registration ticket 30 мин, mfa 5 мин). Refresh-токены — не JWT (opaque, хэш в БД), ротацию не чувствуют: по ним фронт молча получает новые access-токены уже под NEW.
5. Финализация **одной правкой Doppler**: значение NEXT → `JWT_SECRET`, очистить `JWT_SECRET_NEXT`, снять `JWT_USE_NEXT_SECRET` (флаг без ключа = fail-fast) → деплой `api` + `access-api`. Токены эпохи флипа (`kid: next`) продолжают проходить — верификатор перебирает весь набор, `kid` только упорядочивает перебор.

⚠️ Шаг 5 без шага 4 (финализация раньше, чем истекли OLD-токены) = тот самый force-logout, от которого механизм защищает. Между шагами 3 и 5 обязан пройти час.

**Abort после флипа** (передумали на шаге 3–4): НЕ чистить `JWT_SECRET_NEXT` сразу — токены эпохи флипа подписаны им и умрут с 401 до истечения. Порядок: снять только `JWT_USE_NEXT_SECRET` → деплой `api` (подписант вернулся на старый ключ) → выждать тот же час → очистить `JWT_SECRET_NEXT` → деплой `api` + `access-api`.

## Провижининг / ротация паролей ролей (PR-7, не путать с Doppler-секретами приложения)

```
docker compose run --rm --name uk-provision-roles provision-roles
```

Требует `DEPLOY_UID`/`DEPLOY_GID` в env и коннект от суперюзера — `uk_bot`/`profk_bot` уже без `CREATEROLE`, использовать `uk_admin` через `docker exec uk-postgres psql -U uk_admin` при ручном перезапуске.

Post-rollout verifier-log: `docs/audit/2026-07-15-pr7-rollout.md`.

## ИИ-менеджер и мониторинг отключений (2026-10-28, в репо, не раскатаны)

- Doppler-ключи: `AI_MANAGER_ENABLED`, `AI_MANAGER_MODEL` (деф. `claude-sonnet-5-5`), `AI_MANAGER_EFFORT`, `AI_MANAGER_LLM_TIMEOUT` — сервисам `app` и `api`; общий `ANTHROPIC_API_KEY` с Group Intake. Миграций нет.
- news-watch: `NEWS_WATCH_ENABLED`, `NEWS_WATCH_SERVICE_TOKEN` (api + news-watcher), `TG_API_ID`, `TG_API_HASH`, `NEWS_WATCH_TG_SESSION`; миграция 028 через `migrate` ДО `api`; фронт — build-arg `VITE_NEWS_WATCH_ENABLED`; юзербот — `COMPOSE_PROFILES=news-watch`. Edge-allowlist `/api/v2/news-watch` на обеих площадках ДО включения. Детали → `docs/tech/AI_MANAGER.md`, `docs/tech/NEWS_WATCH.md`.
