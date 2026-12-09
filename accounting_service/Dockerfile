FROM python:3.11-slim@sha256:cdbd05fb6f457ca275ff51ce00d93d865ca0b6a25f5ffb08262d94f6835771e5
# A12-18: исправления безопасности ОС поверх закреплённого digest — иначе images-scan
# (CRITICAL с готовым исправлением) блокирует promote.
RUN apt-get update && apt-get upgrade -y --no-install-recommends && rm -rf /var/lib/apt/lists/*
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY accounting_service/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir --require-hashes -r requirements.txt && useradd -u 10001 -m accounting
COPY --chown=accounting:accounting accounting_service /app/accounting_service
USER accounting
EXPOSE 8102
CMD ["uvicorn", "accounting_service.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8102", "--no-access-log"]
