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
    COMPOSE="-f docker-compose.yml -f docker-compose.media.yml -f docker-compose.infrasafe.yml" ;;
  profk)
    DIR="/opt/uk"; DB="profk_management"; AGE_CONF="/etc/backup/backup.conf"
    COMPOSE="-f docker-compose.yml -f docker-compose.profk.yml -f docker-compose.payments.yml" ;;
  *) echo "usage: $0 <profk|infrasafe> <sha> [--with-migrations] [--frontend-only] [--check]"; exit 2 ;;
esac
[ -n "$SHA" ] || { echo "STOP: не указан коммит"; exit 2; }

BACKUPS="$HOME/db-backups"
RETAIN_DAYS=30
# Пути, которые не попадают в образы: их правка выкатывается без пересборки сервера.
SERVER_PATHS='^(uk_management_bot|alembic|access_control|media_service|resource-accounting|payment_control|scripts/entrypoint|Dockerfile|docker-compose|requirements)'

cd "$DIR"
step() { echo; echo "=== $(date -u +%H:%M:%S) $*"; }
stop() { echo "STOP: $*"; exit 3; }
dc() { doppler run --project uk-management --config "$SITE" -- docker compose $COMPOSE "$@"; }
psql_db() { docker exec uk-postgres psql -U uk_admin -d "$DB" -Atc "$1"; }
running() { docker inspect -f '{{.State.Running}}' "$1" 2>/dev/null | grep -qx true; }

step "предполётная проверка ($SITE)"
[ "$(git branch --show-current)" = "main" ] || stop "чекаут не на main"
[ -z "$(git status --porcelain --untracked-files=no)" ] || stop "чекаут грязный"
# Проверка из файла сценария: в инлайн-команде ssh pgrep находит сам себя.
if pgrep -f "docker compose|docker-compose" >/dev/null; then stop "идёт чужая compose-команда"; fi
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
NEW_MIGRATIONS="$(echo "$CHANGED" | grep -E '^alembic/versions/.*\.py$' || true)"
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
PAY_BEFORE="$(docker exec uk-management-api env | grep -c '^PAYMENT_SERVICE_' || true)"
LABEL="pre-${PREV:0:8}"
echo "ok: main @ ${PREV:0:8} → ${TARGET:0:8}; схема $DB_VER; файлов: $(echo "$CHANGED" | grep -c .)"
echo "миграций: $(echo "$NEW_MIGRATIONS" | grep -c . || true); режим: $([ "$FRONTEND_ONLY" = 1 ] && echo frontend || echo полный)"
if [ "$CHECK" = 1 ]; then echo "CHECK_OK"; exit 0; fi

if [ -n "$NEW_MIGRATIONS" ]; then
  step "дамп $DB перед миграцией (age, права 600)"
  umask 077
  mkdir -p "$BACKUPS"
  BASE="$BACKUPS/${DB}_${LABEL}_${DB_VER}_$(date -u +%Y%m%dT%H%M%SZ).dump"
  docker exec uk-postgres pg_dump -U uk_admin -Fc "$DB" > "$BASE.tmp"
  docker exec -i uk-postgres pg_restore -l < "$BASE.tmp" > /dev/null || stop "дамп не читается pg_restore"
  age -r "$AGE_RECIPIENT" -o "$BASE.age" "$BASE.tmp"
  rm -f "$BASE.tmp"
  echo "дамп: $BASE.age ($(du -h "$BASE.age" | cut -f1))"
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
for c in uk-management-api uk-access-api uk-management-bot uk-frontend uk-group-intake-bot; do
  running "$c" || continue
  img="$(docker inspect "$c" --format '{{.Config.Image}}')"; img="${img%%:*}"
  docker tag "$(docker inspect "$c" --format '{{.Image}}')" "$img:$LABEL"
  ROLLBACK_IMAGES="$ROLLBACK_IMAGES $img"
  echo "$c → $img:$LABEL"
done

step "чекаут → ${TARGET:0:8}"
git merge -q --ff-only "$TARGET"
git log --oneline -1

export DEPLOY_UID="$(id -u)" DEPLOY_GID="$(id -g)"
step "сборка: $BUILD"
dc build -q $BUILD
if [ "$FRONTEND_ONLY" = 0 ]; then
  step "migrate"
  dc run --rm --no-deps --name uk-migrate migrate 2>&1 | tail -3
fi
for svc in $SERVICES; do
  step "up $svc"
  dc up -d --no-deps --wait --wait-timeout 120 "$svc"
done
if [ "$GROUP_INTAKE" = 1 ]; then
  step "group-intake-bot"
  dc --profile group-intake build -q group-intake-bot
  dc --profile group-intake up -d --no-deps --wait --wait-timeout 120 group-intake-bot
fi

step "итог"
docker ps --format '{{.Names}} {{.Status}}' | grep -E '^uk-(management-api|management-bot|access-api|frontend|group-intake-bot) ' || true
NEW_VER="$(psql_db 'select version_num from alembic_version')"
echo "схема: $DB_VER → $NEW_VER"
PAY_AFTER="$(docker exec uk-management-api env | grep -c '^PAYMENT_SERVICE_' || true)"
[ "$PAY_AFTER" = "$PAY_BEFORE" ] || echo "ВНИМАНИЕ: платёжных переменных у api было $PAY_BEFORE, стало $PAY_AFTER"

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
if [ "$GROUP_INTAKE" = 1 ]; then
  echo "  doppler run --project uk-management --config $SITE -- docker compose $COMPOSE --profile group-intake up -d --no-deps --force-recreate group-intake-bot"
fi
echo "DEPLOY_DONE ${TARGET:0:8}"
