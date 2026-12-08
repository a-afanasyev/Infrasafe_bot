# Dockerfile для Media Service
FROM python:3.11-slim@sha256:cdbd05fb6f457ca275ff51ce00d93d865ca0b6a25f5ffb08262d94f6835771e5
# A12-18: исправления безопасности ОС поверх закреплённого digest — иначе images-scan
# (CRITICAL с готовым исправлением) блокирует promote.
RUN apt-get update && apt-get upgrade -y --no-install-recommends && rm -rf /var/lib/apt/lists/*

# A9-P3-26: gcc убран — весь hash-locked requirements.txt (psycopg2-binary,
# pillow, uvloop и пр.) ставится готовыми колёсами на python:3.11-slim
# linux/amd64 и arm64; других системных пакетов сервису не нужно.

# Создание пользователя для запуска приложения
RUN useradd --create-home --shell /bin/bash media_user

# Установка рабочей директории
WORKDIR /app

# Копирование requirements и установка зависимостей
COPY requirements.txt .
# AUD7-ENG-03: requirements.txt — hash-locked (uv pip compile requirements.in).
RUN pip install --no-cache-dir --require-hashes -r requirements.txt

# Копирование кода приложения
COPY app/ ./app/
COPY migrations/ ./migrations/
COPY run_migrations.py .

# Каталог кэша превью создаём В ОБРАЗЕ и с нужным владельцем: именованный том
# монтируется сюда, а Docker берёт владельца с этого пути образа. Без него том
# оказался бы root:root, и media_user не смог бы в него писать.
RUN mkdir -p /app/.preview-cache

# Изменение владельца файлов
RUN chown -R media_user:media_user /app

# Переключение на непривилегированного пользователя
USER media_user

# Переменные окружения
ENV PYTHONPATH=/app
ENV PYTHONUNBUFFERED=1

# Порт приложения
EXPOSE 8000

# Health check
# urllib вместо requests (AUD6-P2-35): requests жил в зависимостях только ради
# этой строки, а оба прод-compose и так перекрывают healthcheck urllib-версией.
HEALTHCHECK --interval=30s --timeout=10s --start-period=30s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/api/v1/health/ready', timeout=5)" || exit 1

# Команда запуска
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]