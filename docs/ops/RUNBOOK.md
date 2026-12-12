# RUNBOOK — эксплуатация UK Management

> _Последнее редактирование: 2026-10-31_

Операционный справочник по прод-стеку UK Management (Telegram-бот + REST API + React-дашборд + медиа-сервис + контроль доступа). Истина — код и compose-файлы; при расхождении доверять им, а не этому документу.

> Пилот/трайл. Все заявки на проде — тестовые. Cutover-релизы выполняются как обычный релиз, без ночного окна и stop-the-world.

---

## 1. Карта контейнеров и портов

Набор compose-файлов зависит от площадки — **единственный источник истины: таблица «Площадка → COMPOSE» в `.claude/skills/uk-deploy/SKILL.md`** (profk: base + `docker-compose.profk.yml` + `docker-compose.payments.yml`; 105: base + `docker-compose.media.yml` + `docker-compose.infrasafe.yml`). Ниже `$COMPOSE` — значение из этой таблицы. Контроль доступа (`access-api`) объявлен в основном `docker-compose.yml`.

| Контейнер | Сервис (compose) | Образ / сборка | Host-порт (127.0.0.1) | Порт в контейнере | Роль |
|---|---|---|---|---|---|
| `uk-management-bot` | `app` | `Dockerfile` | — (health 8000 внутри) | 8000 | Telegram-бот (aiogram) |
| `uk-management-api` | `api` | `Dockerfile.api` | `8085` | 8080 | REST + WS дашборда, применяет миграции |
| `uk-access-api` | `access-api` | `Dockerfile.access` | `8087` (`ACCESS_API_HOST_PORT`) | 8080 | Домен контроля доступа (ANPR/шлагбаумы) |
| `uk-frontend` | `frontend` | `frontend/Dockerfile` | `3002` | 80 | Nginx со сборкой SPA дашборда |
| `uk-postgres` | `postgres` | `postgres:15-alpine` | `5432` | 5432 | PostgreSQL (общая БД `uk_management`) |
| `uk-redis` | `redis` | `redis:7-alpine` | `6379` | 6379 | Redis (кэш, rate-limit, pub/sub) |
| `uk-media-service` | `media-service` | `media_service/Dockerfile` | `8009` | 8000 | Медиа-сервис (фото), лог. БД `uk_media` |

Ссылки: `docker-compose.yml:8` (`app`), `:67` (`api`), `:113` (`access-api`), `:173` (`postgres`), `:220` (`redis`), `:254` (`frontend`); `docker-compose.media.yml:9` (`media-service`).

Заметки:
- Все host-порты биндятся только на `127.0.0.1` — снаружи доступ идёт через edge-nginx (InfraSafe), не напрямую.
- `access-api` host-порт = **8087** (`docker-compose.yml:157`). 8086 на shared-деплое занят influxdb — не переназначать на него.
- Edge ходит в `access-api:8080` по docker-сети `uk-network`; host-порт нужен только для локальной диагностики.
- Сеть фиксированного имени `uk-network` (`docker-compose.yml:283`) — без префикса каталога проекта.

Домен: `infrasafe.uz`. Edge/реверс-прокси: контейнер `infrasafe-nginx-1` (сторона InfraSafe), дашборд смонтирован под префиксом `/uk/`, API — под `/uk/api/*` с prefix-allowlist SEC-22.

---

## 2. Каноничная выкатка на прод

Выполнять из корня репозитория на прод-хосте. Полный набор compose-файлов площадки (`$COMPOSE` из таблицы SKILL) указывается в каждой команде. **ARCH-106: `.env` и `media_service/.env` на прод-хостах очищены от секретов — ЛЮБАЯ compose-команда без обёртки `doppler run --` упадёт на `:?`-интерполяции** (это желаемый fail-fast). `<cfg>` = `profk` или `infrasafe` — по хосту. Mapping имён media (`MEDIA_*` в Doppler → `TELEGRAM_BOT_TOKEN`/`SECRET_KEY`/`DATABASE_URL` в контейнере) и ротация webhook-секретов → `.claude/skills/uk-deploy/SKILL.md`.

Ниже описан путь со сборкой на хосте. **Registry-режим (A9-P2-20, opt-in)** вместо шага 2 (`build`) делает `pull` образов `ghcr.io/a-afanasyev/uk-*:sha-<полный SHA>`, которые собрал и проверил CI. Флаги фронта в этом режиме берутся из `deploy/frontend-flags/`. Включение, разовая настройка GHCR и откат описаны в SKILL uk-deploy, раздел «Registry-режим».

```bash
# 0. Обязательное окружение (PR-7 provision-roles интерполируется на уровне файла)
export DEPLOY_UID=$(id -u) DEPLOY_GID=$(id -g)
# bash (в zsh нужен ${=COMPOSE}); COMPOSE — строго из таблицы «Площадка → COMPOSE» в .claude/skills/uk-deploy/SKILL.md:
#   profk: COMPOSE="-f docker-compose.yml -f docker-compose.profk.yml -f docker-compose.payments.yml -f docker-compose.accounting.yml"
#   105:   COMPOSE="-f docker-compose.yml -f docker-compose.media.yml -f docker-compose.infrasafe.yml -f docker-compose.accounting.yml"
: "${COMPOSE:?задайте COMPOSE своей площадки из таблицы SKILL — без него compose поднимет стек без overlay}"

# 1. Забрать код
git pull --ff-only

# 2. Пересобрать образы (bot/api/access-api/migrate/frontend/media-service)
doppler run --project uk-management --config <cfg> -- \
  docker compose $COMPOSE build

# 3. Миграции — ОБЯЗАТЕЛЬНЫЙ шаг перед up (см. §4)
doppler run --project uk-management --config <cfg> -- \
  docker compose $COMPOSE run --rm --no-deps --name uk-migrate migrate
# 3b. media-service: тот же «до up» контракт, но ТОЛЬКО если появился новый файл
#     в media_service/migrations/ (Base.metadata.create_all не альтерит существующие
#     таблицы — см. §4). profiles: ["tools"], поэтому bare `up -d` его не подхватит:
doppler run --project uk-management --config <cfg> -- \
  docker compose $COMPOSE run --rm --no-deps --name uk-media-migrate media-migrate

# 4. Поднять core-сервисы (--no-deps: не трогать stateful postgres/redis/resource-postgres)
doppler run --project uk-management --config <cfg> -- \
  docker compose $COMPOSE up -d --no-deps --wait --wait-timeout 120 api access-api app

# 5. Остальное по необходимости (frontend/media-service — если менялись)
doppler run --project uk-management --config <cfg> -- \
  docker compose $COMPOSE up -d --no-deps frontend media-service
#    media-service: секреты тоже из Doppler (ARCH-106 Phase 2). Меняли несекретную часть
#    media_service/.env (каналы, ALLOWED_ORIGINS) — добавить --force-recreate: env_file
#    не входит в config-hash, а docker restart файл вообще не перечитывает.

# 6. Убедиться, что миграции применились (см. §4): «Migrations complete.» печатает
#    сам one-shot `migrate` (scripts/entrypoint-migrate.sh) в stdout шага 3, в логах
#    api его нет — там только read-only preflight. Итоговая проверка — по БД:
docker exec uk-postgres psql -U uk_admin -d <profk_management|uk_management> -Atc "SELECT version_num FROM alembic_version;"
```

Критично:
- **НИКОГДА не использовать `--remove-orphans`.** На прод-хосте живут контейнеры вне этого compose-набора (`uk-caddy`, и при рассинхроне — `uk-media-service`); `--remove-orphans` их снесёт.
- **`--no-deps` обязателен на каждом `run`/`up`** — без него Compose вправе (пере)создать stateful `postgres`/`redis`/`resource-postgres`; они вне routine-деплоя, их ротация — отдельная координированная процедура (см. `.claude/skills/uk-deploy/SKILL.md`).
- **Секреты подхватываются обычным `up -d`**: Doppler-значения входят в `environment:` и меняют config-hash — Compose пересоздаёт контейнер сам. `--force-recreate` нужен только если изменились НЕсекретные значения в `.env` (env_file не входит в config-hash) — тогда добавить его к шагу 4/5 точечно.
- **`resource-api`/`resource-worker` — не в общей пачке**: отдельный осознанный шаг, процедура и pre-check → `.claude/skills/uk-deploy/SKILL.md`.
- Bootstrap Doppler CLI на новом хосте (service-token, scoped на deploy-каталог) → `.claude/skills/uk-deploy/SKILL.md`.
- Сборка/деплой по SSH — запускать в detached/`nohup`-режиме, чтобы обрыв сессии не прервал `build` (см. память по detached-build).
- Точечная пересборка одного сервиса (например, только фронт):
  ```bash
  : "${COMPOSE:?задайте COMPOSE своей площадки из таблицы SKILL (см. §2 шаг 0)}"
  doppler run --project uk-management --config <cfg> -- \
    docker compose $COMPOSE build frontend
  doppler run --project uk-management --config <cfg> -- \
    docker compose $COMPOSE up -d --no-deps --force-recreate frontend
  ```
  Проверить имя сервиса (`frontend`, не `uk-frontend`) — команды compose оперируют именами сервисов, а не `container_name`. Doppler-обёртка нужна даже фронту: `:?`-гарды интерполируются на уровне всего файла.

---

## 3. Откат

```bash
# 1. Вернуться на предыдущий рабочий коммит/тег
git log --oneline -n 10          # найти предыдущий рабочий SHA
git checkout <good-sha>          # или git reset --hard <good-sha> — ТОЛЬКО с подтверждением владельца

# 2. Пересобрать и пересоздать (doppler-обёртка обязательна — .env без секретов, ARCH-106;
#    $COMPOSE — из таблицы SKILL, как в §2)
export DEPLOY_UID=$(id -u) DEPLOY_GID=$(id -g)
# bash (в zsh нужен ${=COMPOSE}); COMPOSE — строго из таблицы «Площадка → COMPOSE» в .claude/skills/uk-deploy/SKILL.md:
#   profk: COMPOSE="-f docker-compose.yml -f docker-compose.profk.yml -f docker-compose.payments.yml -f docker-compose.accounting.yml"
#   105:   COMPOSE="-f docker-compose.yml -f docker-compose.media.yml -f docker-compose.infrasafe.yml -f docker-compose.accounting.yml"
: "${COMPOSE:?задайте COMPOSE своей площадки из таблицы SKILL — без него compose поднимет стек без overlay}"
doppler run --project uk-management --config <cfg> -- \
  docker compose $COMPOSE build
doppler run --project uk-management --config <cfg> -- \
  docker compose $COMPOSE up -d --no-deps --force-recreate api access-api app
```

Важно про откат миграций:
- Alembic-миграции **не откатываются автоматически** откатом кода. Прод-схема останется на `head` предыдущего деплоя.
- Откат схемы (`alembic downgrade`) выполнять только вручную и только при подтверждённой необходимости — многие миграции необратимы/содержат backfill. Downgrade — тем же one-shot сервисом `migrate` под `uk_migrator` (runtime-роли api DDL не имеют, см. §4):
  `doppler run --project uk-management --config <cfg> -- docker compose $COMPOSE run --rm --no-deps --entrypoint python migrate -m alembic downgrade <rev>`. `--entrypoint` обязателен: штатный `entrypoint-migrate.sh` аргументы не читает и без него выполнил бы `upgrade head`. Образ `migrate` — НОВОЙ версии (старый не знает ревизий, которые откатываете); `scripts/deploy-host.sh` печатает готовую команду в лог выкатки.
- Деструктивные git-операции (`reset --hard`, `force push`) — только с явным подтверждением владельца.

### Откат media_service/migrations/0001_publication_lock.sql

У `media_service`-миграций (в отличие от Alembic) нет автоматического downgrade — только ручной SQL:

```sql
ALTER TABLE media_files DROP COLUMN IF EXISTS publication_locked;
```

**Обязательное предусловие перед этим откатом**: у ВСЕХ строк `work_reports` с непустым `locked_media_ids` сначала снять публикацию (manager API `/unpublish` либо напрямую в БД). Пока `publication_locked` = true у файла, это единственный механизм, гарантирующий, что байты не будут заархивированы/удалены из-под ещё технически опубликованного отчёта — снос колонки при живых залоченных медиа теряет эту гарантию молча (ошибки не будет, просто данные окажутся уязвимы к архивации).

### Зависшие publication-lock и транзиентные статусы медиа

Сага публикации распределена между БД бота (`work_reports`) и БД media-service (`media_files`) без two-phase commit, поэтому крэш посреди неё оставляет расхождение. Самолечение идемпотентно и не требует ручного SQL:

```bash
# Сверка со стороны UK: расстрявшие publishing → pending, осиротевшие локи снять,
# недостающие взять заново, плюс вызов maintenance-ручки media-service (ниже).
# Автоматически выполняется при открытии очереди модерации (POST /work-reports/sync,
# троттл 5 мин на воркер) — ручной вызов нужен только для немедленной диагностики.
curl -X POST https://<host>/uk/api/v2/work-reports/reconcile -b "uk_access=<manager-cookie>"

# Только media-service (archiving → active, deleting → deleted для строк старше порога).
# Внутренний эндпоинт, наружу не проброшен — звать из docker-сети.
docker exec uk-management-api curl -s -X POST \
  "http://media-service:8000/api/v1/media/maintenance/resolve-stale-transitions?older_than_minutes=15" \
  -H "X-API-Key: $MEDIA_API_KEY"
```

Направления восстановления `archiving`/`deleting` намеренно разные: при `archiving` байты гарантированно на месте (копирование в архив ничего не удаляет) → возврат в `active`; при `deleting` Telegram-сообщение могло уже исчезнуть → терминальным считается `deleted`, потому что возврат в `active` отдал бы наружу ссылку на возможно удалённый файл.

---

## 4. Проверка миграций

**PR-7 (F-01) раскатан на оба прода 2026-07-15.** `scripts/entrypoint-api.sh`/`entrypoint-access.sh` больше НЕ гоняют `alembic upgrade head` — только read-only preflight (`uk_management_bot/dbops/db_preflight.py`), сравнивающий `alembic_version` с зашитым в образ на этапе сборки `EXPECTED_ALEMBIC_HEAD`; при рассинхроне контейнер падает `exit 1` ДО старта Uvicorn. Миграции — отдельный one-shot `docker compose run --rm --name uk-migrate migrate` (`scripts/entrypoint-migrate.sh`: `alembic upgrade head` → `uk_management_bot/dbops/acl_reconcile.py` → `alembic check`), **обязателен перед каждым `up -d api access-api app`** — забытый шаг не «тихо не сломается», а уронит preflight на первом же старте контейнера.

В образе бота (`uk-management-bot`) alembic по-прежнему отсутствует, `scripts/entrypoint-bot.sh` просто запускает процесс.

Владелец схемы (`public`) и всех объектов — `uk_migration_owner` (`NOLOGIN`); миграции выполняются под `uk_migrator` (`LOGIN NOINHERIT`) через `SET SESSION ROLE uk_migration_owner` в `alembic/env.py`. Runtime-контейнеры (`app`/`api`/`access-api`) подключаются под `uk_bot_runtime`/`uk_api_runtime`/`uk_access_runtime` — только DML через `uk_app_rw`/`access_app_rw`, без DDL/ownership. Credentials — `.secrets/roles/.env.<role>` (не в общем `.env`), генерируются `docker compose run --rm --name uk-provision-roles provision-roles`. Полный verifier-log обоих rollout'ов: `docs/audit/2026-07-15-pr7-rollout.md`.

Текущий head — последний файл в `alembic/versions/` (на 2026-10-31 — `028`, `0028_news_watch.py`).

```bash
# Успех миграций — в stdout one-shot шага `run --rm … migrate` (scripts/entrypoint-migrate.sh):
#   Running database migrations… / Running ACL-reconciliation helper… / Verifying schema… /
#   Migrations complete.  В логах api этих строк НЕТ — там только read-only preflight.

# Текущая ревизия схемы в БД (read-only; alembic есть в api-образе, DDL оттуда — нет)
docker exec uk-management-api python -m alembic current

# Сверить с head репозитория
docker exec uk-management-api python -m alembic heads

# Реальная запись в БД (когда есть подозрение на дрейф alembic_version vs схема)
docker exec uk-postgres psql -U uk_bot -d uk_management -c "SELECT version_num FROM alembic_version;"
```

Мина дрейфа: `alembic_version` может опережать реальную схему (штамп без применённого DDL). При подозрении — проверять фактическое наличие столбцов/таблиц через `information_schema`, а не только `alembic current`.

---

## 5. Добавление edge-allowlist (SEC-22)

Edge-nginx (InfraSafe, контейнер `infrasafe-nginx-1`) проксирует `/uk/api/*` по prefix-allowlist. **Новый SPA-эндпоинт `/api/v2/*` (или иной новый префикс) вернёт 404 на edge, пока его префикс не добавлен в allowlist.** Симптом бывает замаскирован (например, «MFA Invalid code» при исправном OTP — на самом деле 404 на edge).

Файл: `nginx.production.conf` (сторона InfraSafe/edge — проверить точный путь на прод-хосте, репозиторий может быть отдельный).

Процедура:
```bash
# 1. Добавить префикс в allowlist в nginx.production.conf
#    (location-блок с проксированием на нужный upstream)

# 2. Проверить синтаксис
docker exec infrasafe-nginx-1 nginx -t

# 3. Применить без рестарта (graceful reload)
docker exec infrasafe-nginx-1 nginx -s reload
```

Тонкость сопоставления префиксов: путь со слэшем на конце (`profile/`) не матчит bare-префикс `/api/v2/profile` — расхождение слэша ломало вход в дашборд. Сверять форму префикса точно с тем, что шлёт SPA.

---

## 6. Свежие грабли (обязательно к прочтению перед деплоем)

| Грабля | Симптом | Что делать |
|---|---|---|
| `--remove-orphans` | Снесены `uk-caddy` / `uk-media-service` | Никогда не передавать этот флаг в `up`/`down` на проде |
| `.env` duplicate-key | Compose берёт **последнее** значение дублирующегося ключа → «загадочно неверная» переменная | `grep -cE '^KEY=' .env` должен вернуть `1`; убрать дубли |
| `.env` не подхватился | Изменил `.env`, но контейнер работает по-старому | `up -d --force-recreate` (обычный `up -d` не перечитывает env без пересоздания) |
| Новый `/api/v2/*` → 404 на edge | SPA-запрос 404/«MFA Invalid code» при исправном коде | Добавить префикс в edge-allowlist SEC-22 (§5) |
| access-api порт | Конфликт с influxdb | Host-порт = 8087, НЕ 8086 (`docker-compose.yml:157`) |
| Stale-chunk фронта | «Ошибка загрузки страницы» на lazy-роутах у открытой сессии после редеплоя фронта (404 стухшего chunk) | Авто-reload по `vite:preloadError` (PR #175); воркэраунд — `Ctrl+Shift+R` |
| Redis под паролем | pub/sub/rate-limit не работают, если `REDIS_PASSWORD` задан, но URL без auth | `REDIS_PUBSUB_URL` не хардкодить — деривится из `REDIS_URL` с паролем (`docker-compose.yml:83-87`) |
| compose orphan `uk-caddy` | — | Прод-деплой всегда полным набором `$COMPOSE` площадки (таблица SKILL), без `--remove-orphans` |
| `media-migrate` без полного env | Падает ДО применения миграций (импорт `Settings` эагерно валидирует переменные) | Нужны все Doppler-секреты без безопасного дефолта в `Settings` — те же, что у `media-service` (не только `MEDIA_DATABASE_URL`); `REDIS_URL` — единственное сознательное исключение (migrate не трогает Redis, `redis_url` имеет дефолт) — частичный env иначе крашится на импорте |

---

## 7. Базовый troubleshooting

Прод использует реальные имена контейнеров (`uk-*`), **не** `*-dev` (те — из `docker-compose.dev.yml`, локальная разработка).

```bash
# Статус и health всех сервисов ($COMPOSE — из таблицы SKILL, см. §2 шаг 0)
: "${COMPOSE:?задайте COMPOSE своей площадки из таблицы SKILL}"
doppler run --project uk-management --config <cfg> -- docker compose $COMPOSE ps

# Логи
docker logs uk-management-bot --tail 50
docker logs uk-management-api --tail 50
docker logs uk-access-api --tail 50
docker logs uk-media-service --tail 50

# PostgreSQL: готовность и таблицы
docker exec uk-postgres pg_isready -U uk_bot -d uk_management
docker exec uk-postgres psql -U uk_bot -d uk_management -c "\dt"
docker exec uk-postgres psql -U uk_bot -d uk_management -c "SELECT COUNT(*) FROM requests;"

# Redis: ping (с паролем, если задан REDIS_PASSWORD)
docker exec uk-redis redis-cli ping
docker exec uk-redis sh -c 'redis-cli -a "$REDIS_PASSWORD" ping'   # если Redis под паролем

# Health-эндпоинты (изнутри контейнеров)
docker exec uk-management-api curl -sf http://localhost:8080/health
docker exec uk-access-api    curl -sf http://localhost:8080/health
# в образе media нет curl — проверка тем же python, что и healthcheck (БД включительно)
docker exec uk-media-service python -c "import urllib.request; print(urllib.request.urlopen('http://localhost:8000/api/v1/health/ready', timeout=5).read())"
```

Диагностика по симптомам:
- Дашборд не грузится / 404 на API → проверить edge-allowlist SEC-22 (§5) и что `uk-frontend`/`api` подняты.
- Бот молчит → `docker logs uk-management-bot`; в UZ нет IPv6-egress, стек форсит IPv4 (`docker-compose.yml:22-24`) — при `TelegramNetworkError` проверять этот sysctl.
- Миграции не применились → §4; `api` не стартует, если `alembic upgrade head` упал.
- «Странная» переменная окружения → проверить дубли в `.env` (§6).

---

## 8. Ссылки

- Бэкапы и восстановление БД: [BACKUPS.md](BACKUPS.md) — реестр покрытия обоих хостов, RPO/RTO, restore-репетиция.

- Dev-окружение: корневой `README.md`; добавление страниц дашборда: `frontend/README.md`
- Фронтенд: `frontend/README.md`
- Локализация: `docs/LOCALIZATION_GUIDE.md`
- Compose: `docker-compose.yml`, `docker-compose.media.yml`, `docker-compose.profk.yml`, `docker-compose.payments.yml`, `docker-compose.dev.yml` (какие поднимать на площадке — таблица в SKILL)
- Entrypoint API (миграции): `scripts/entrypoint-api.sh`
