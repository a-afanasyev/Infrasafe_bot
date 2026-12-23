#!/usr/bin/env bash
# Выкатка ровно указанного коммита main на площадку (A13-04). Запускать НА ХОСТЕ из
# deploy-каталога (обрыв ssh выкатке не мешает):
#
#   nohup bash scripts/deploy-host.sh <profk|infrasafe> <sha> [--with-migrations] \
#         [--frontend-only] [--check] > ~/deploy-<метка>.log 2>&1 &
#
#   --check            только предполётные проверки, ничего не меняет
#   --with-migrations  разрешить выкатку с новыми миграциями (без флага — стоп,
#                      если между HEAD и <sha> есть файлы alembic/versions)
#   --frontend-only    пересобрать только frontend; стоп, если менялся серверный код
#
# Шаги: предполётные стопы → (при миграциях) зашифрованный дамп БД → метки отката
# образов `:pre-<HEAD>` → `git merge --ff-only <sha>` → сборка → migrate → up →
# проверка → печать процедуры отката. Откат сам не выполняется.
# Наборы compose-файлов обязаны совпадать с таблицей «Площадка → COMPOSE» в
# .claude/skills/uk-deploy/SKILL.md (гейт test_deploy_runbook_compose_ssot.py).
set -euo pipefail
export PATH="$HOME/.local/bin:$PATH"

SITE="${1:-}"; SHA="${2:-}"; shift 2 || true
CHECK=0; MIGRATIONS=0; FRONTEND_ONLY=0
for a in "$@"; do
  case "$a" in
    --check) CHECK=1 ;;
    --with-migrations) MIGRATIONS=1 ;;
    --frontend-only) FRONTEND_ONLY=1 ;;
    *) echo "STOP: неизвестный флаг $a"; exit 2 ;;
  esac
done

case "$SITE" in
  infrasafe)
    DIR="$HOME/uk"; DB="uk_management"; AGE_CONF="$HOME/.backup/backup.conf"
    COMPOSE="-f docker-compose.yml -f docker-compose.media.yml -f docker-compose.infrasafe.yml -f docker-compose.accounting.yml" ;;
  profk)
    DIR="/opt/uk"; DB="profk_management"; AGE_CONF="/etc/backup/backup.conf"
    COMPOSE="-f docker-compose.yml -f docker-compose.profk.yml -f docker-compose.payments.yml -f docker-compose.accounting.yml" ;;
  *) echo "usage: $0 <profk|infrasafe> <sha> [--with-migrations] [--frontend-only] [--check]"; exit 2 ;;
esac
[ -n "$SHA" ] || { echo "STOP: не указан коммит"; exit 2; }

BACKUPS="$HOME/db-backups"
RETAIN_DAYS=30
# Пути, которые не попадают в образы: их правка выкатывается без пересборки сервера.
SERVER_PATHS='^(uk_management_bot|alembic|access_control|media_service|resource-accounting|payment_control|accounting_service|scripts/entrypoint|Dockerfile|docker-compose|requirements)'
# Сервис учёта материалов («Материалы v2»): выкатывается, только если менялся он сам.
ACCOUNTING_PATHS='^(accounting_service/|docker-compose\.accounting\.yml$)'

# Сервисы вне сценария: их каталоги меняются в main, а выкатываются отдельным шагом SKILL.
MANUAL_PATHS='^(media_service|resource-accounting|payment_control|news_watcher)/'

cd "$DIR"
step() { echo; echo "=== $(date -u +%H:%M:%S) $*"; }
stop() { echo "STOP: $*"; exit 3; }
dc() { doppler run --project uk-management --config "$SITE" -- docker compose $COMPOSE "$@"; }
psql_db() { docker exec uk-postgres psql -U uk_admin -d "$DB" -Atc "$1"; }
running() { docker inspect -f '{{.State.Running}}' "$1" 2>/dev/null | grep -qx true; }
api_env_names() { docker exec uk-management-api env 2>/dev/null | cut -d= -f1 | sort; }
# provision-roles интерполирует их даже в `config` — нужны до первой compose-команды.
export DEPLOY_UID="$(id -u)" DEPLOY_GID="$(id -g)"

step "предполётная проверка ($SITE)"
[ "$(git branch --show-current)" = "main" ] || stop "чекаут не на main"
[ -z "$(git status --porcelain --untracked-files=no)" ] || stop "чекаут грязный"
# Проверка из файла сценария: в инлайн-команде ssh pgrep находит сам себя.
if pgrep -f "docker compose|docker-compose" >/dev/null; then stop "идёт чужая compose-команда"; fi
# Запущенный сервис проекта, которого нет в наборе `-f`, — признак overlay, о котором сценарий
# не знает: пересоздание api без него молча снимает его переменные (2026-12-11: учёт материалов).
PROJECT="$(docker inspect uk-management-api --format '{{index .Config.Labels "com.docker.compose.project"}}' 2>/dev/null || true)"
if [ -n "$PROJECT" ]; then
  DECLARED="$(dc --profile '*' config --services 2>/dev/null | sort)"
  [ -n "$DECLARED" ] || stop "compose не разобрал набор: $COMPOSE"
  ORPHANS="$(docker ps --filter "label=com.docker.compose.project=$PROJECT" --format '{{.Label "com.docker.compose.service"}}' \
    | sort -u | comm -23 - <(echo "$DECLARED"))"
  [ -z "$ORPHANS" ] || stop "запущены сервисы вне набора -f ($(echo $ORPHANS)) — добавьте overlay в COMPOSE и таблицу SKILL"
fi
git fetch -q origin main
TARGET="$(git rev-parse --verify -q "$SHA^{commit}")" || stop "коммит $SHA не найден"
git merge-base --is-ancestor "$TARGET" origin/main || stop "${TARGET:0:8} не входит в origin/main"
PREV="$(git rev-parse HEAD)"
git merge-base --is-ancestor "$PREV" "$TARGET" || stop "HEAD хоста ${PREV:0:8} не предок ${TARGET:0:8}"
[ "$PREV" != "$TARGET" ] || stop "хост уже на ${TARGET:0:8}"

DB_VER="$(psql_db 'select version_num from alembic_version')"
API_HEAD="$(docker exec uk-management-api cat /app/EXPECTED_ALEMBIC_HEAD 2>/dev/null || true)"
[ "$DB_VER" = "$API_HEAD" ] || stop "схема БД $DB_VER ≠ ожидаемой образом api ($API_HEAD)"

CHANGED="$(git diff --name-only "$PREV" "$TARGET")"
NEW_MIGRATIONS="$(echo "$CHANGED" | grep -E '^(alembic|accounting_service/migrations)/versions/.*\.py$' || true)"
# Миграции учёта меняют отдельную БД uk_accounting — её дамп снимается вместе с основной.
DUMP_DBS="$DB"
if grep -q '^accounting_service/' <<< "$NEW_MIGRATIONS"; then DUMP_DBS="$DB uk_accounting"; fi
if [ -n "$NEW_MIGRATIONS" ] && [ "$MIGRATIONS" = 0 ]; then
  echo "$NEW_MIGRATIONS"; stop "в выкатке миграции — нужен --with-migrations"
fi
if [ "$FRONTEND_ONLY" = 1 ] && echo "$CHANGED" | grep -qE "$SERVER_PATHS"; then
  echo "$CHANGED" | grep -E "$SERVER_PATHS"; stop "--frontend-only, но менялся серверный код"
fi
AGE_RECIPIENT=""
if [ -n "$NEW_MIGRATIONS" ]; then
  AGE_RECIPIENT="$(sed -n 's/^PEER_AGE_RECIPIENT=//p' "$AGE_CONF" | tr -d "\"'" | head -1)"
  [ -n "$AGE_RECIPIENT" ] || stop "нет PEER_AGE_RECIPIENT в $AGE_CONF — дамп не зашифровать"
  command -v age >/dev/null || stop "не установлен age"
fi
ENV_BEFORE="$(api_env_names)"
MANUAL="$(grep -oE "$MANUAL_PATHS" <<< "$CHANGED" | tr -d / | sort -u | tr '\n' ' ' || true)"
ACCOUNTING_CHANGED=0
if [ "$FRONTEND_ONLY" = 0 ] && grep -qE "$ACCOUNTING_PATHS" <<< "$CHANGED"; then ACCOUNTING_CHANGED=1; fi
LABEL="pre-${PREV:0:8}"
echo "ok: main @ ${PREV:0:8} → ${TARGET:0:8}; схема $DB_VER; файлов: $(echo "$CHANGED" | grep -c .)"
echo "миграций: $(echo "$NEW_MIGRATIONS" | grep -c . || true); режим: $([ "$FRONTEND_ONLY" = 1 ] && echo frontend || echo полный)"
if [ "$ACCOUNTING_CHANGED" = 1 ]; then echo "сервис учёта: сборка + accounting-migrate"; fi
if [ -n "$MANUAL" ]; then echo "ВНИМАНИЕ: менялись, но сценарий их НЕ выкатывает: $MANUAL"; fi
if [ "$CHECK" = 1 ]; then echo "CHECK_OK"; exit 0; fi

# Сбой до первой миграции: чекаут возвращается на прежний коммит. Иначе HEAD уже новый, и
# следующая выкатка не увидит миграций между PREV и HEAD — применит их без флага и дампа.
# Незашифрованный дамп не переживает сценарий при любом исходе.
CHECKOUT_MOVED=0
TMP_DUMP=""
on_exit() {
  local rc=$?
  if [ -n "$TMP_DUMP" ]; then rm -f "$TMP_DUMP"; fi
  if [ "$rc" != 0 ] && [ "$CHECKOUT_MOVED" = 1 ]; then
    if git reset -q --keep "$PREV"; then
      echo "СБОЙ до миграций: чекаут возвращён на ${PREV:0:8}, контейнеры не менялись"
    else
      echo "СБОЙ до миграций: чекаут НЕ возвращён — вручную: git reset --keep ${PREV:0:8}"
    fi
  fi
  exit "$rc"
}
trap on_exit EXIT
trap 'exit 130' INT TERM HUP

if [ -n "$NEW_MIGRATIONS" ]; then
  step "дамп $DUMP_DBS перед миграцией (age, права 600)"
  umask 077
  mkdir -p "$BACKUPS"
  for dump_db in $DUMP_DBS; do
    BASE="$BACKUPS/${dump_db}_${LABEL}_${DB_VER}_$(date -u +%Y%m%dT%H%M%SZ).dump"
    TMP_DUMP="$BASE.tmp"
    docker exec uk-postgres pg_dump -U uk_admin -Fc "$dump_db" > "$BASE.tmp"
    docker exec -i uk-postgres pg_restore -l < "$BASE.tmp" > /dev/null || stop "дамп $dump_db не читается pg_restore"
    age -r "$AGE_RECIPIENT" -o "$BASE.age" "$BASE.tmp"
    rm -f "$BASE.tmp"
    TMP_DUMP=""
    echo "дамп: $BASE.age ($(du -h "$BASE.age" | cut -f1))"
  done
  umask 022  # иначе новые файлы чекаута и образов получили бы права 600
fi
step "удаление дампов старше $RETAIN_DAYS дней"
find "$BACKUPS" -maxdepth 1 -type f -mtime +"$RETAIN_DAYS" -print -delete 2>/dev/null || true
find "$BACKUPS" -maxdepth 1 -type f ! -perm 600 -exec chmod 600 {} + 2>/dev/null || true

if [ "$FRONTEND_ONLY" = 1 ]; then
  SERVICES="frontend"; BUILD="frontend"
else
  SERVICES="api access-api app frontend"; BUILD="api access-api app migrate frontend"
fi
GROUP_INTAKE=0
if [ "$FRONTEND_ONLY" = 0 ] && running uk-group-intake-bot; then GROUP_INTAKE=1; fi

step "метки отката образов (:$LABEL)"
ROLLBACK_IMAGES=""
for c in uk-management-api uk-access-api uk-management-bot uk-frontend uk-group-intake-bot uk-accounting-api; do
  running "$c" || continue
  img="$(docker inspect "$c" --format '{{.Config.Image}}')"; img="${img%%:*}"
  docker tag "$(docker inspect "$c" --format '{{.Image}}')" "$img:$LABEL"
  ROLLBACK_IMAGES="$ROLLBACK_IMAGES $img"
  echo "$c → $img:$LABEL"
done

step "чекаут → ${TARGET:0:8}"
CHECKOUT_MOVED=1
git merge -q --ff-only "$TARGET"
git log --oneline -1

step "сборка: $BUILD"
dc build -q $BUILD
if [ "$ACCOUNTING_CHANGED" = 1 ]; then dc build -q accounting-api accounting-migrate; fi
if [ "$GROUP_INTAKE" = 1 ]; then dc --profile group-intake build -q group-intake-bot; fi
CHECKOUT_MOVED=0  # дальше меняются схема и контейнеры: откат — по печатаемой процедуре
if [ "$FRONTEND_ONLY" = 0 ]; then
  step "migrate"
  dc run --rm --no-deps --name uk-migrate migrate 2>&1 | tail -3
fi
if [ "$ACCOUNTING_CHANGED" = 1 ]; then
  # Сервис учёта — до api: api проксирует в него, новая схема нужна раньше клиента.
  step "сервис учёта: accounting-migrate, up"
  dc run --rm --no-deps accounting-migrate 2>&1 | tail -3
  dc up -d --no-deps --wait --wait-timeout 120 accounting-api
fi
for svc in $SERVICES; do
  step "up $svc"
  dc up -d --no-deps --wait --wait-timeout 120 "$svc"
done
if [ "$GROUP_INTAKE" = 1 ]; then
  step "group-intake-bot"
  dc --profile group-intake up -d --no-deps --wait --wait-timeout 120 group-intake-bot
fi

step "итог"
docker ps --format '{{.Names}} {{.Status}}' | grep -E '^uk-(management-api|management-bot|access-api|frontend|group-intake-bot) ' || true
NEW_VER="$(psql_db 'select version_num from alembic_version')"
echo "схема: $DB_VER → $NEW_VER"
# Пропавшая переменная api = overlay выпал из набора (платежи, учёт); значения не печатаем.
LOST_ENV="$(comm -23 <(echo "$ENV_BEFORE") <(api_env_names))"
[ -z "$LOST_ENV" ] || echo "ВНИМАНИЕ: у api пропали переменные: $(echo $LOST_ENV)"

if [ -n "$MANUAL" ]; then echo "ОСТАЛОСЬ ВРУЧНУЮ (шаги SKILL): $MANUAL"; fi

step "процедура отката (сама не выполняется)"
echo "  export DEPLOY_UID=\$(id -u) DEPLOY_GID=\$(id -g)"
if [ "$NEW_VER" != "$DB_VER" ]; then
  echo "  # 1) схема назад — образом migrate НОВОЙ версии (старый не знает новых ревизий):"
  echo "  doppler run --project uk-management --config $SITE -- docker compose $COMPOSE run --rm --no-deps --entrypoint python migrate -m alembic downgrade $DB_VER"
  echo "  #    необратимая миграция → восстановление из дампа (docs/ops/BACKUPS.md, ключ age у владельца)"
fi
echo "  # $([ "$NEW_VER" != "$DB_VER" ] && echo 2 || echo 1)) прежние образы и чекаут:"
for img in $ROLLBACK_IMAGES; do echo "  docker tag $img:$LABEL $img:latest"; done
echo "  git checkout -q ${PREV:0:8}"
echo "  doppler run --project uk-management --config $SITE -- docker compose $COMPOSE up -d --no-deps --force-recreate $SERVICES"
if [ "$ACCOUNTING_CHANGED" = 1 ]; then
  echo "  doppler run --project uk-management --config $SITE -- docker compose $COMPOSE up -d --no-deps --force-recreate accounting-api"
  echo "  #    схема uk_accounting назад — accounting-migrate НОВОЙ версии: alembic -c accounting_service/alembic.ini downgrade <ревизия>"
fi
if [ "$GROUP_INTAKE" = 1 ]; then
  echo "  doppler run --project uk-management --config $SITE -- docker compose $COMPOSE --profile group-intake up -d --no-deps --force-recreate group-intake-bot"
fi
echo "DEPLOY_DONE ${TARGET:0:8}"
