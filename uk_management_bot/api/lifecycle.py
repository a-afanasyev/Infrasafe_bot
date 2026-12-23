"""ARCH-012: API application lifespan extracted from `api/main.py`.

Owns the FastAPI startup/shutdown contextmanager and the background loops
(outbox processor, hourly reconciliation, daily outbox retention) plus the
startup rate-limit backend probe. Kept import-light and free of route
definitions so `main.py` stays a thin assembly module.
"""
import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from uk_management_bot.api.rate_limit import rate_limit_backend_status
from uk_management_bot.config.settings import settings

_logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Логирование — ПЕРВЫМ делом, иначе всё, что пишет остальной startup, уходит
    # в никуда. `setup_structured_logging()` конфигурирует root-логгер, но звался
    # только из main.py бота; API запускается через `uvicorn api.main:app` и его
    # не вызывал. Uvicorn настраивает лишь свои логгеры, поэтому прикладной
    # logger.info() не имел ни одного handler'а и пропадал (WARNING+ вытекал
    # случайно, через logging.lastResort). Заметили, когда в api-логах не
    # оказалось ни одной строки о регистрации бота уведомлений.
    #
    # Побочная польза: в проде формат тот же JSON, что у бота, и включается
    # SecurityFilter — редакция секретов в сообщениях (уведомления логируют
    # пользовательские данные при сбое отправки).
    try:
        from uk_management_bot.utils.structured_logger import setup_structured_logging
        setup_structured_logging()
    except Exception:
        # Логирование не должно быть причиной отказа старта API.
        logging.getLogger(__name__).exception("structured logging setup failed")

    # startup — launch outbox processor if enabled
    from uk_management_bot.services.webhook_sender import process_outbox

    async def _outbox_loop():
        while True:
            try:
                await process_outbox()
            except Exception:
                _logger.exception("Outbox processor error")
            await asyncio.sleep(10)

    async def _news_broadcast_loop():
        # Outbox-рассылки жителям: новости каналов (сам выходит без
        # NEWS_WATCH_ENABLED) и записи раздела «Новости и уведомления» (всегда).
        from uk_management_bot.api.news_watch.broadcast import run_broadcast_cycle
        from uk_management_bot.api.notices.broadcast import run_notices_broadcast_cycle
        cycles = (("news_watch", run_broadcast_cycle), ("notices", run_notices_broadcast_cycle))
        while True:
            for name, cycle in cycles:
                try:
                    stats = await cycle()
                    if stats.get("processed"):
                        _logger.info("%s broadcast cycle: %s", name, stats)
                except Exception:
                    _logger.exception("%s broadcast error", name)
            await asyncio.sleep(30)

    async def _reconciliation_loop():
        # Run reconciliation hourly. Sleep first so we don't slam startup.
        await asyncio.sleep(300)  # 5 min warmup
        while True:
            # Each reconciler imports + runs inside its own try/except so an
            # ImportError or runtime failure in one cannot mask or skip the
            # other. Imports are deferred (not module-level) on purpose —
            # keeps lifespan startup resilient to a recon-module bug.
            try:
                from uk_management_bot.services.reconciliation import reconcile_buildings
                result = await reconcile_buildings()
                _logger.info("reconcile_buildings cycle: %s", result)
            except Exception:
                _logger.exception("Reconciliation (buildings) error")
            try:
                from uk_management_bot.services.reconciliation import reconcile_requests
                req_result = await reconcile_requests()
                _logger.info("reconcile_requests cycle: %s", req_result)
            except Exception:
                _logger.exception("Reconciliation (requests) error")
            await asyncio.sleep(3600)  # 1 hour

    async def _materials_posting_loop():
        # «Материалы v2», design 2.1: доведение проведений, оставшихся `prepared`
        # без ответа сервиса учёта (сбой связи на шаге «Готово»).
        from uk_management_bot.database.session import AsyncSessionLocal
        from uk_management_bot.services.request_materials import awaiting
        from uk_management_bot.services.request_materials.posting import reconcile_stale

        while True:
            await asyncio.sleep(300)
            try:
                checked = await reconcile_stale(AsyncSessionLocal)
                if checked:
                    _logger.info("materials posting reconcile: %s stale", checked)
            except Exception:
                _logger.exception("materials posting reconcile error")
            try:  # И5: заявки «ждёт склад» после снятия блокировки
                closed = await awaiting.settle(AsyncSessionLocal)
                if closed:
                    _logger.info("materials awaiting stock: %s closed", closed)
            except Exception:
                _logger.exception("materials awaiting stock error")

    async def _outbox_retention_loop():
        # OPS-105: purge old 'sent' outbox records daily. Sleep first so we
        # don't run a DELETE during startup churn.
        from uk_management_bot.services.data_retention import run_retention
        from uk_management_bot.services.outbox_retention import (
            purge_dead_refresh_tokens,
            purge_old_sent_outbox,
        )

        await asyncio.sleep(600)  # 10 min warmup
        while True:
            try:
                result = await purge_old_sent_outbox()
                _logger.info("Outbox retention cycle: %s", result)
                _logger.info("Refresh-token retention cycle: %s", await purge_dead_refresh_tokens())
                # A12-09: сроки хранения (по умолчанию — только подсчёт в лог).
                await run_retention(
                    dry_run=settings.RETENTION_DRY_RUN,
                    notifications_days=settings.RETENTION_NOTIFICATIONS_DAYS,
                    requests_years=settings.RETENTION_REQUESTS_YEARS,
                )
            except Exception:
                _logger.exception("Outbox retention error")
            await asyncio.sleep(86400)  # 24 hours

    # SEC-062: surface rate-limiter backend degradation loudly at startup.
    # Fail-open is deliberate, but silent fallback to per-worker in-memory
    # counters must be alertable — log ERROR if Redis is the configured backend
    # yet unreachable.
    try:
        rl_status = await rate_limit_backend_status()
        if rl_status["configured_backend"] == "redis" and rl_status["redis_reachable"] is False:
            _logger.error(
                "Rate-limit Redis backend unreachable at startup — limiter degraded "
                "to per-worker in-memory counters (effective limit ~Nx per worker). "
                "Check REDIS_URL / Redis availability."
            )
        else:
            _logger.info("Rate-limit backend status: %s", rl_status)
    except Exception:
        _logger.exception("Rate-limit backend probe failed")

    # COD-03: register a single API-process Bot as the shared notification bot.
    # API endpoints notify via notification_service._get_shared_bot() (feedback,
    # transfer/acceptance reminders); without registration that helper lazily
    # creates a Bot whose aiohttp session is never closed (leak). Here we own one
    # HTML bot on the uvicorn loop and close it on shutdown.
    api_bot = None
    try:
        from uk_management_bot.services.notification_service import set_shared_bot
        from uk_management_bot.utils.telegram_client import build_bot

        api_bot = build_bot(settings.BOT_TOKEN)
        set_shared_bot(api_bot)
        app.state.notification_bot = api_bot
        _logger.info("API notification bot registered")
    except Exception:
        _logger.exception("Failed to register API notification bot")

    task = None
    materials_task = None
    reconcile_task = None
    retention_task = None
    news_task = None
    # Рассылка записей раздела «Новости и уведомления» не зависит от news-watch.
    news_task = asyncio.create_task(_news_broadcast_loop())
    _logger.info("Broadcast loop started (30s interval; news-watch=%s)", settings.NEWS_WATCH_ENABLED)
    if settings.ACCOUNTING_MODE == "live":
        materials_task = asyncio.create_task(_materials_posting_loop())
    if settings.INFRASAFE_WEBHOOK_ENABLED:
        task = asyncio.create_task(_outbox_loop())
        _logger.info("Webhook outbox processor started (10s interval)")
        reconcile_task = asyncio.create_task(_reconciliation_loop())
        _logger.info("Reconciliation loop started (1h interval, advisory-lock guarded)")
    # Refresh-токены и сроки хранения чистятся и там, где вебхуки выключены.
    retention_task = asyncio.create_task(_outbox_retention_loop())
    _logger.info("Outbox retention loop started (24h interval, 30-day window)")
    yield
    # shutdown
    for bg_task in (task, reconcile_task, retention_task, news_task, materials_task):
        if bg_task:
            bg_task.cancel()
            try:
                await bg_task
            except asyncio.CancelledError:
                pass
    # Close the API notification bot + reset the shared-bot global.
    try:
        from uk_management_bot.services.notification_service import set_shared_bot
        if api_bot is not None:
            await api_bot.session.close()
        set_shared_bot(None)
    except Exception:
        _logger.exception("Error closing API notification bot")
    # A9-P2-9: общий httpx-клиент Bot API (`api/telegram_send.py`); aclose() не поднимает.
    from uk_management_bot.api import telegram_send
    await telegram_send.aclose()
    # Dispose DB connection pools
    try:
        from uk_management_bot.database.session import async_engine
        if async_engine:
            await async_engine.dispose()
            _logger.info("API DB pool disposed")
    except Exception:
        _logger.exception("Error disposing DB pool")
