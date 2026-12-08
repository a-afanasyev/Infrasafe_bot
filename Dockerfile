# Dockerfile для UK Management Bot
# Используем официальный Python образ версии 3.11
# slim версия для уменьшения размера образа
# Base запинен по digest (tag: python:3.11-slim) — стабильный cache-key pip-слоя,
# чтобы ре-таг базы наверху не инвалидировал его и не гонял pip по сети заново.
# Обновлять digest осознанно при апгрейде базы.
FROM python:3.11-slim@sha256:cdbd05fb6f457ca275ff51ce00d93d865ca0b6a25f5ffb08262d94f6835771e5
# A12-18: исправления безопасности ОС поверх закреплённого digest — иначе images-scan
# (CRITICAL с готовым исправлением) блокирует promote.
RUN apt-get update && apt-get upgrade -y --no-install-recommends && rm -rf /var/lib/apt/lists/*

# Устанавливаем метаданные образа
LABEL maintainer="UK Management Bot Team"
LABEL description="Telegram бот для управляющей компании"
LABEL version="1.0.0"

# Устанавливаем рабочую директорию в контейнере
# Это директория, где будет находиться код приложения
WORKDIR /app

# Устанавливаем системные зависимости
# A9-P2-19: gcc/g++ убраны — все пакеты runtime-лока (и dev-набора) ставятся
# готовыми колёсами на python:3.11-slim linux/amd64 и linux/arm64 (проверено
# `pip download --only-binary=:all:` по requirements.txt для обеих платформ).
# Появится пакет без колеса — сборка упадёт явно; тогда builder-стейдж, как в
# Dockerfile.api, а не компилятор в прод-слое.
RUN apt-get update && apt-get install -y \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

# Копируем файлы зависимостей
# Сначала копируем requirements.txt для оптимизации кэширования Docker слоев
COPY requirements.txt .
COPY requirements-dev.txt .

# A9-P2-19: dev-deps по умолчанию ВЫКЛЮЧЕНЫ — прод-образ (compose `app`, CI
# images-build → GHCR) не несёт pytest/mypy/ruff из нехэшированного
# requirements-dev.txt. Тест-пути включают их ЯВНО `--build-arg INSTALL_DEV=true`:
# scripts/test-ci-local.sh (`make test-ci`), `make build`/`make build-bot`
# (петля `make test`). Dockerfile.dev (docker-compose.dev.yml) ставит dev всегда.
ARG INSTALL_DEV=false

# PIP_RETRIES / PIP_DEFAULT_TIMEOUT — устойчивость к транзиентным флапам PyPI CDN
# (деплой 2026-06-25: ReadTimeout / "from versions: none" на здоровой сети
# посреди установки). Дефолты (5 ретраев / 15с) были слишком жёсткими.
ENV PIP_RETRIES=10 \
    PIP_DEFAULT_TIMEOUT=60

# Устанавливаем Python зависимости
# --no-cache-dir уменьшает размер образа
# A10-INF-07: pip НЕ обновляем — «последний с PyPI в момент сборки» делал слой
# недетерминированным; pip из digest-пиненной базы достаточен для hash-lock'а.
RUN pip install --no-cache-dir -r requirements.txt && \
    if [ "$INSTALL_DEV" = "true" ]; then \
        pip install --no-cache-dir -r requirements-dev.txt; \
    fi

# Копируем весь код приложения
# Копируем папку uk_management_bot в контейнер
COPY uk_management_bot/ ./uk_management_bot/

# Контроль доступа (ТЗ §6.4): общий доменный слой access_control должен быть в
# bot-образе — раздел жителя зовёт access_control.services.resident.* в процессе на
# общей БД (как в Dockerfile.api). Зависимости лёгкие (sqlalchemy + domain-модели,
# без fastapi) — в том же общем repo.
COPY access_control ./access_control

# Юзербот мониторинга отключений (news_watcher/): свой образ (news_watcher/Dockerfile),
# но его юниты (tests/services/test_news_watcher_unit.py) гоняются набором 2 в этом
# образе — без пакета `pytest tests/services` падает на сборе (CI-раннер видит его
# через PYTHONPATH=workspace, образ — только то, что скопировано). Telethon не нужен:
# watcher.py импортирует только httpx/stdlib, telethon — лениво в main.py.
COPY news_watcher/ ./news_watcher/

# Копируем тесты
COPY tests/ ./tests/

# pytest-конфиг (testpaths, asyncio_mode, import-mode) — без него
# `docker exec uk-management-bot pytest` игнорирует config и собирает не тот скоуп
COPY pyproject.toml ./

# PR-7 (F-01): EXPECTED_ALEMBIC_HEAD — бот не гоняет alembic, но сравнивает
# схему на старте (read-only preflight) с тем же зашитым в образ head, что и
# api/access-api. Однослойная сборка (без builder/runtime split) — этот RUN
# идёт ДО chown -R app:app ниже и наследует владение вместе со всем /app.
COPY alembic.ini ./
COPY alembic/versions ./alembic/versions/
RUN python -c "from alembic.config import Config; from alembic.script import ScriptDirectory; \
    head = ScriptDirectory.from_config(Config('alembic.ini')).get_current_head(); \
    assert head, 'EXPECTED_ALEMBIC_HEAD: get_current_head() returned empty — versions/ empty or not copied'; \
    print(head)" \
    > /app/EXPECTED_ALEMBIC_HEAD \
 && test -s /app/EXPECTED_ALEMBIC_HEAD \
 && test $(wc -w < /app/EXPECTED_ALEMBIC_HEAD) -eq 1

# Создаем пользователя для безопасности
# Запуск приложения от имени непривилегированного пользователя
RUN useradd --create-home --shell /bin/bash app && \
    chown -R app:app /app

# Копируем entrypoint скрипт
COPY scripts/entrypoint-bot.sh /app/entrypoint.sh
USER root
RUN chmod +x /app/entrypoint.sh

# Переключаемся на пользователя app
USER app

ENTRYPOINT ["/app/entrypoint.sh"]

# Устанавливаем переменные окружения по умолчанию
# Эти переменные можно переопределить при запуске контейнера
ENV PYTHONPATH=/app
ENV PYTHONUNBUFFERED=1
ENV LOG_LEVEL=INFO

# Открываем порт для health checks
# Бот работает через Telegram API, но порт нужен для проверки состояния
EXPOSE 8000

# Создаем health check
# Проверяем доступность приложения каждые 30 секунд
HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')" || exit 1

# Команда запуска приложения
# Запускаем бота через Python модуль
CMD ["python", "uk_management_bot/main.py"]
