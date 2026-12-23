"""
Главное FastAPI приложение для Media Service
"""

import logging
import secrets
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
import time


from app.core.config import settings
from app.db.database import init_db, check_db_connection
from app.services.telegram_client import close_telegram_client, get_telegram_client
from app.api.v1.router import api_router
from app.schemas import ErrorResponse, ValidationErrorResponse

# Настройка логирования
logging.basicConfig(
    level=logging.INFO if not settings.debug else logging.DEBUG,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)

# E1 (второй рубеж): маскирование токена бота в message и traceback на root.
from app.core.log_sanitize import install_root_filter  # noqa: E402
install_root_filter()

logger = logging.getLogger(__name__)


# Колонки, которые create_all на существующих БД не добавит — их приносят
# migrations/*.sql (шаг media-migrate до старта сервиса).
_MIGRATED_COLUMNS = {
    "publication_locked": "0001_publication_lock.sql",
    "uploaded_by_telegram_id": "0002_uploaded_by_telegram_id.sql",
    "content_sha256": "0003_content_sha256.sql",
    "content_phash": "0004_content_phash.sql",
}


def _check_migrated_columns() -> None:
    """Fail-fast preflight: колонки из migrations/*.sql должны существовать.

    На свежих БД их создаёт create_tables() (через модель) — там проверка
    проходит тривиально. На существующих БД (profk.uz, infrasafe.uz) create_all
    их не добавит (создаёт только отсутствующие таблицы) — нужен шаг
    media-migrate. Импорт engine — внутри функции, чтобы не тревожить порядок
    импортов модуля на верхнем уровне.
    """
    from sqlalchemy import inspect
    from app.db.database import engine

    columns = {c["name"] for c in inspect(engine).get_columns("media_files")}
    missing = [f"{col} ({mig})" for col, mig in _MIGRATED_COLUMNS.items() if col not in columns]
    if missing:
        raise RuntimeError(
            "media_files is missing migrated column(s): " + ", ".join(missing)
            + " — run media_service/migrations (media-migrate) before starting this service."
        )


@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Жизненный цикл приложения
    """
    # Startup
    logger.info("Starting Media Service...")

    try:
        # Инициализация базы данных
        await init_db()
        logger.info("Database initialized successfully")

        # Preflight: колонка publication_locked должна существовать
        # (на pre-existing БД её добавляет только миграция 0001, не create_all)
        _check_migrated_columns()

        # Проверка подключения к БД
        if not check_db_connection():
            logger.error("Database connection failed!")
            raise RuntimeError("Database connection failed")

        # A9-P2-15: один Telegram-клиент (Bot + aiohttp-сессия + httpx-пул)
        # на процесс; раньше — новый на каждый запрос и без закрытия.
        get_telegram_client()

        logger.info("Media Service started successfully")

    except Exception as e:
        logger.error(f"Failed to start Media Service: {e}")
        raise

    try:
        yield
    finally:
        # Shutdown
        logger.info("Shutting down Media Service...")
        await close_telegram_client()


# Создание FastAPI приложения
app = FastAPI(
    title="UK Media Service",
    description="Микросервис для управления медиа-файлами через Telegram каналы",
    version="1.0.0",
    docs_url="/docs" if settings.debug else None,
    redoc_url="/redoc" if settings.debug else None,
    openapi_url="/openapi.json" if settings.debug else None,
    lifespan=lifespan
)

# CORS — internal service, restrict to known origins
_media_origins = []
if settings.allowed_origins and settings.allowed_origins != "*":
    _media_origins = [o.strip() for o in settings.allowed_origins.split(",") if o.strip()]

app.add_middleware(
    CORSMiddleware,
    allow_origins=_media_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-API-Key"],
)

# Добавляем сжатие
app.add_middleware(GZipMiddleware, minimum_size=1000)


# Middleware для логирования запросов
@app.middleware("http")
async def log_requests(request: Request, call_next):
    start_time = time.time()

    # Логируем запрос
    logger.info(f"Request: {request.method} {request.url.path}")

    # Выполняем запрос
    response = await call_next(request)

    # Логируем время выполнения
    process_time = time.time() - start_time
    logger.info(f"Response: {response.status_code} - {process_time:.3f}s")

    return response


# API-key authentication middleware
# Exempt paths that don't require auth (basic health checks only)
# /health/ready — цель docker healthcheck: отвечает только «БД жива/нет».
_AUTH_EXEMPT_PATHS = {"/api/v1/health", "/api/v1/health/ready", "/", "/version", "/docs", "/redoc", "/openapi.json"}


@app.middleware("http")
async def api_key_auth(request: Request, call_next):
    # Exempt health check endpoints
    path = request.url.path.rstrip("/")
    if path in ("/health", "/ping", "/api/v1/health"):
        return await call_next(request)

    # Require API key for all other paths
    if not settings.api_keys_list:
        return JSONResponse(status_code=401, content={"error": "API keys not configured"})

    # Exempt paths
    if path in _AUTH_EXEMPT_PATHS:
        return await call_next(request)

    # Check API key
    api_key = request.headers.get("X-API-Key")
    # E5: сравнение без ранних выходов по содержимому (timing-safe);
    # длина у compare_digest не скрывается — это принятое свойство.
    key_ok = api_key is not None and any(
        secrets.compare_digest(api_key, known) for known in settings.api_keys_list
    )
    if not key_ok:
        return JSONResponse(
            status_code=401,
            content={"error": "unauthorized", "message": "Invalid or missing API key"},
        )

    return await call_next(request)


# Обработчики ошибок
@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    """
    Обработчик HTTP исключений
    """
    logger.warning(f"HTTP error {exc.status_code}: {exc.detail}")

    return JSONResponse(
        status_code=exc.status_code,
        content=ErrorResponse(
            error="http_error",
            message=exc.detail
        ).model_dump()
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    """
    Обработчик ошибок валидации
    """
    logger.warning(f"Validation error: {exc.errors()}")

    return JSONResponse(
        status_code=422,
        content=ValidationErrorResponse(
            message="Ошибка валидации данных",
            errors=exc.errors()
        ).model_dump()
    )


@app.exception_handler(Exception)
async def general_exception_handler(request: Request, exc: Exception):
    """
    Общий обработчик исключений
    """
    logger.error(f"Unexpected error: {exc}", exc_info=True)

    if settings.debug:
        error_detail = str(exc)
    else:
        error_detail = "Внутренняя ошибка сервера"

    return JSONResponse(
        status_code=500,
        content=ErrorResponse(
            error="internal_error",
            message=error_detail
        ).model_dump()
    )


# Подключение роутеров
app.include_router(api_router)


# Корневой эндпоинт
@app.get("/")
async def root():
    """
    Корневой эндпоинт
    """
    return {
        "service": "UK Media Service",
        "version": "1.0.0",
        "status": "running",
        "docs": "/docs" if settings.debug else "disabled in production"
    }


# Эндпоинт для проверки версии
@app.get("/version")
async def version():
    """
    Информация о версии сервиса
    """
    return {
        "service": "UK Media Service",
        "version": "1.0.0",
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "app.main:app",
        host="0.0.0.0",
        port=8000,
        reload=settings.debug,
        log_level="info"
    )