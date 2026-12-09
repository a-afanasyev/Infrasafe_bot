"""UK Management API — application assembly.

ARCH-012: this module is intentionally thin. The startup/shutdown lifecycle
lives in `api/lifecycle.py`; inline endpoints were extracted to
`api/routes/{health,announcements,media_proxy}.py`. Here we only build the
FastAPI app, wire middleware/exception handlers, and include routers.
"""
import logging

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from slowapi.errors import RateLimitExceeded

from uk_management_bot.api.rate_limit import limiter, rate_limit_exceeded_handler
from uk_management_bot.config.settings import settings as _settings

# Sentry error tracking with FastAPI integration (optional)
if _settings.SENTRY_DSN:
    import sentry_sdk
    from sentry_sdk.integrations.fastapi import FastApiIntegration
    sentry_sdk.init(
        dsn=_settings.SENTRY_DSN,
        integrations=[FastApiIntegration()],
        traces_sample_rate=0.1,
        environment="production" if not _settings.DEBUG else "development",
    )

from uk_management_bot.api.lifecycle import lifespan
from uk_management_bot.api.auth.router import router as auth_router
from uk_management_bot.api.requests.router import router as requests_router
from uk_management_bot.api.requests.executor_actions import router as requests_executor_router
from uk_management_bot.api.requests.photos import router as requests_photos_router
from uk_management_bot.api.requests.materials import router as requests_materials_router
from uk_management_bot.api.requests.address_bind import router as requests_address_router
from uk_management_bot.api.callcenter.router import router as callcenter_router
# DEAD-08 (PR-11): api/notifications удалён — 0 вызовов с фронта, 0 хитов в
# прод-access-логах, закрыт edge-allowlist'ом SEC-22; модель Notification
# живёт (бот-уведомления).
from uk_management_bot.api.profile.router import router as profile_router
from uk_management_bot.api.ws.router import router as ws_router
from uk_management_bot.api.rbac.router import router as rbac_router
from uk_management_bot.api.shifts.router import router as shifts_router
from uk_management_bot.api.shifts.executor_router import router as executor_shifts_router
from uk_management_bot.api.requests.stats_router import router as requests_stats_router
from uk_management_bot.api.requests.pool_router import router as requests_pool_router
from uk_management_bot.api.requests.handover import router as requests_handover_router
from uk_management_bot.api.addresses.router import router as addresses_router
from uk_management_bot.api.residents.router import router as residents_router
from uk_management_bot.api.residents.deletion import router as residents_deletion_router
from uk_management_bot.api.public.router import router as public_router
from uk_management_bot.api.board_config.router import router as board_config_router
from uk_management_bot.api.work_reports.router import router as work_reports_router
from uk_management_bot.api.elevators.router import router as elevators_router
from uk_management_bot.api.news_watch.router import router as news_watch_router
from uk_management_bot.api.notices.router import router as notices_router
from uk_management_bot.api.cleaning.router_manage import router as cleaning_manage_router
from uk_management_bot.api.cleaning.router_exec import router as cleaning_exec_router
from uk_management_bot.api.cleaning.router_control import router as cleaning_control_router
from uk_management_bot.api.cleaning.router_resident import (
    public_router as cleaning_public_router,
    router as cleaning_resident_router,
)
from uk_management_bot.api.work_reports.public_router import router as work_reports_public_router
from uk_management_bot.api.elevators.public_router import router as elevators_public_router
from uk_management_bot.api.passports.router import router as passports_router
from uk_management_bot.api.auto_manager.router import router as auto_manager_router
from uk_management_bot.api.webhooks.router import router as webhooks_router
from uk_management_bot.api.registration.router import router as registration_router
from uk_management_bot.api.feedback.router import router as feedback_router
from uk_management_bot.api.group_intake.router import router as monitored_groups_router
from uk_management_bot.api.materials.router import router as materials_router
from uk_management_bot.api.accounting.router import router as accounting_router
from uk_management_bot.api.payment_control.router import router as payment_control_router
from uk_management_bot.api.resource_accounting.router import router as resource_accounting_router
from uk_management_bot.api.routes.health import router as health_router
from uk_management_bot.api.routes.announcements import router as announcements_router
from uk_management_bot.api.routes.media_proxy import router as media_router
from uk_management_bot.config.settings import settings

_logger = logging.getLogger(__name__)


# Disable interactive docs in prod (plan §4.6, §7.5).
# Public OpenAPI surface increases attack/scrape risk; ops gets schemas via repo:
# `docs/tech/openapi.json` (AUD5-PRAC-8) — снапшот генерируется
# `scripts/dump_openapi.py` и сверяется CI-гейтом, поэтому обещание «схема в
# репозитории» теперь исполняется, а не только заявлено.
_docs_kwargs = {} if settings.DEBUG else {
    "docs_url": None,
    "redoc_url": None,
    "openapi_url": None,
}

app = FastAPI(
    title="UK Management API",
    version="2.0.0",
    lifespan=lifespan,
    **_docs_kwargs,
)

app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, rate_limit_exceeded_handler)

# Address-core domain exceptions → HTTP 404/409/422
from uk_management_bot.api.addresses.exception_handlers import (
    register_address_exception_handlers,
)
register_address_exception_handlers(app)

# Residents-domain exceptions → HTTP 404/409/422
from uk_management_bot.api.residents.exception_handlers import (
    register_resident_exception_handlers,
)
register_resident_exception_handlers(app)

# A14-03: ввод, отвергнутый драйвером БД (NUL-байт, число вне int32) → 422, не 500
from uk_management_bot.api.db_error_handlers import register_db_error_handlers
register_db_error_handlers(app)

# CORS — origins come from settings.CORS_ORIGINS (env CORS_ORIGINS, plan §4.1, §7.1).
# allow_credentials=True forbids wildcard "*", so we always pass an explicit list.
# In dev (DEBUG=True) we also accept localhost dev servers and a single
# FRONTEND_URL override for ad-hoc testing without re-deploying.
allowed_origins = list(settings.CORS_ORIGINS)
if settings.DEBUG:
    for dev_origin in ("http://localhost:3000", "http://localhost:3002", "http://localhost:5173"):
        if dev_origin not in allowed_origins:
            allowed_origins.append(dev_origin)
if settings.FRONTEND_URL and settings.FRONTEND_URL not in allowed_origins:
    allowed_origins.append(settings.FRONTEND_URL)

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
    # `X-Total-Count` — размер выборки списка сотрудников. Без явной экспозиции
    # браузер не отдаст заголовок фронту при кросс-доменной раскладке, и счётчик
    # молча откатится на длину страницы (ровно тот обман, который и чинили).
    # `X-Error-Code` — машинный код 409 регистрации (A9-P3-20): без экспозиции
    # кросс-ориджин (dev без прокси) браузер вырежет его, и фронт уйдёт в фолбэк.
    expose_headers=["X-Request-ID", "X-Total-Count", "X-Error-Code", "Retry-After"],
)


# SEC-061: baseline security headers on every response. `setdefault` lets the
# edge proxy (Caddy) override/own a header if it already sets one — we only
# fill gaps. The API serves JSON (never framed), so X-Frame-Options: DENY is
# safe. HSTS is honoured only over HTTPS (the public infrasafe.uz edge); it's
# inert on the internal HTTP hop.
@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault(
        "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
    )
    return response


# AUTH-04 (ревью 2026-11-07): CSRF под cookie-сессией. SameSite=Strict не
# закрывает same-site — поддомены площадки шлют cookie менеджера в «простых»
# (без preflight) POST: form/multipart/text и без тела. Мутация с cookie и без
# Bearer проходит только со своего origin. Bearer (TWA, сервисы) не CSRF-уязвим.
_CSRF_UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_CSRF_SIMPLE_TYPES = frozenset({"application/x-www-form-urlencoded", "multipart/form-data", "text/plain"})
_CSRF_TRUSTED_ORIGINS = frozenset(allowed_origins)


def _csrf_allowed(request: Request) -> bool:
    site = request.headers.get("sec-fetch-site")
    origin = request.headers.get("origin")
    if site == "same-origin":
        return True
    if origin is not None:
        return origin in _CSRF_TRUSTED_ORIGINS
    if site in ("same-site", "cross-site"):
        return False
    # Не браузер (ни Origin, ни Sec-Fetch-*): тело «простого» типа не пускаем.
    content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    return content_type not in _CSRF_SIMPLE_TYPES


class CsrfGuard:
    """Чистый ASGI, не `@app.middleware`: лишний BaseHTTPMiddleware сдвигал
    BackgroundTasks раньше ответа (test_network_outside_tx). Тело не читается."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["method"] in _CSRF_UNSAFE_METHODS:
            from uk_management_bot.api.auth.router import COOKIE_ACCESS_NAME, COOKIE_REFRESH_NAME

            request = Request(scope)
            if ("authorization" not in request.headers
                    and (COOKIE_ACCESS_NAME in request.cookies or COOKIE_REFRESH_NAME in request.cookies)
                    and not _csrf_allowed(request)):
                response = JSONResponse(status_code=403, content={"detail": "csrf_rejected"})
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


app.add_middleware(CsrfGuard)


# Routers
app.include_router(auth_router, prefix="/api/v2/auth", tags=["auth"])
app.include_router(requests_stats_router, prefix="/api/v2/requests", tags=["requests"])
# До requests_router: иначе `GET /{request_number}` перехватит `/pool`.
app.include_router(requests_pool_router, prefix="/api/v2/requests", tags=["requests"])
app.include_router(requests_handover_router, prefix="/api/v2/requests", tags=["requests"])
app.include_router(requests_router, prefix="/api/v2/requests", tags=["requests"])
app.include_router(requests_executor_router, prefix="/api/v2/requests", tags=["requests"])
app.include_router(requests_photos_router, prefix="/api/v2/requests", tags=["requests"])
app.include_router(requests_materials_router, prefix="/api/v2/requests", tags=["requests"])
app.include_router(requests_address_router, prefix="/api/v2/requests", tags=["requests"])
app.include_router(callcenter_router, prefix="/api/v2/callcenter", tags=["callcenter"])
app.include_router(profile_router, prefix="/api/v2/profile", tags=["profile"])
app.include_router(ws_router, prefix="/ws/v2", tags=["websocket"])
# Админка ролей живёт под /api/v2/shifts/employees (префикс открыт на edge) и
# подключается ДО роутера смен: иначе /employees/rbac/... ушёл бы в /employees/{user_id}.
app.include_router(rbac_router, prefix="/api/v2/shifts", tags=["rbac"])
app.include_router(shifts_router, prefix="/api/v2/shifts", tags=["shifts"])
app.include_router(addresses_router, prefix="/api/v2/addresses", tags=["addresses"])
# A12-03: ДО агрегатора «Жителей» — иначе его GET /{resident_id} перехватит путь (422).
app.include_router(residents_deletion_router, prefix="/api/v2/residents/deletion-requests",
                   tags=["residents"])
app.include_router(residents_router, prefix="/api/v2/residents", tags=["residents"])
app.include_router(executor_shifts_router, prefix="/api/v2/executor/shifts", tags=["executor-shifts"])
app.include_router(public_router, prefix="/api/v2/public", tags=["public"])
app.include_router(work_reports_public_router, prefix="/api/v2/public", tags=["public"])
# Виджет статусов лифтов на табло (T16, Р16): тот же заявленный префикс /api/v2/public/.
app.include_router(elevators_public_router, prefix="/api/v2/public", tags=["public"])
app.include_router(board_config_router, prefix="/api/v2", tags=["board-config"])
app.include_router(auto_manager_router, prefix="/api/v2", tags=["auto-manager"])
app.include_router(webhooks_router, prefix="/api/v2/webhooks", tags=["webhooks"])
app.include_router(registration_router, prefix="/api/v2/registration", tags=["registration"])
app.include_router(feedback_router, prefix="/api/v2/feedback", tags=["feedback"])
# ⚠️ Новый префикс: на проде InfraSafe edge требует добавления в allowlist.
app.include_router(monitored_groups_router, prefix="/api/v2/monitored-groups", tags=["group-intake"])
app.include_router(materials_router, prefix="/api/v2/materials", tags=["materials"])
# ⚠️ Новый префикс: на проде InfraSafe edge требует добавления в allowlist
# (см. docs/audit/2026-06-07-infrasafe-edge-allowlist-contract.md) — до заявки
# раздел отвечает 404 на обеих площадках.
app.include_router(payment_control_router, prefix="/api/v2/payment-control", tags=["payment-control"])
# ⚠️ Новый префикс: на проде edge требует добавления в allowlist ДО включения. Гейт — ACCOUNTING_MODE.
app.include_router(accounting_router, prefix="/api/v2/accounting", tags=["accounting"])
app.include_router(work_reports_router, prefix="/api/v2/work-reports", tags=["work-reports"])
# ⚠️ Новый префикс: на проде InfraSafe edge требует добавления в allowlist. Гейт — ELEVATORS_ENABLED.
app.include_router(elevators_router, prefix="/api/v2/elevators", tags=["elevators"])
# ⚠️ Новый префикс: на проде InfraSafe edge требует добавления в allowlist. Гейт — NEWS_WATCH_ENABLED.
app.include_router(news_watch_router, prefix="/api/v2/news-watch", tags=["news-watch"])
# Под префиксом витрины: edge обеих площадок пропускает /api/v2/board-config/*,
# отдельный /api/v2/notices потребовал бы правки allowlist у владельца edge.
app.include_router(notices_router, prefix="/api/v2/board-config/notices", tags=["notices"])
# ⚠️ Новый префикс: на проде edge требует добавления в allowlist ДО включения. Гейт — CLEANING_ENABLED.
app.include_router(cleaning_manage_router, prefix="/api/v2/cleaning", tags=["cleaning"])
app.include_router(cleaning_exec_router, prefix="/api/v2/cleaning", tags=["cleaning"])
app.include_router(cleaning_control_router, prefix="/api/v2/cleaning/control", tags=["cleaning"])
app.include_router(cleaning_resident_router, prefix="/api/v2/cleaning", tags=["cleaning"])
app.include_router(cleaning_public_router, prefix="/api/v2/public", tags=["public"])
# ⚠️ Новый префикс: на проде edge требует добавления в allowlist ДО включения. Гейт — PASSPORT_ENABLED.
app.include_router(passports_router, prefix="/api/v2/passports", tags=["passports"])
app.include_router(resource_accounting_router, prefix="/api/v2/resource-accounting", tags=["resource-accounting"])
# ARCH-012: extracted inline endpoints (absolute paths, no prefix).
app.include_router(health_router)
app.include_router(announcements_router)
app.include_router(media_router)


# Backwards-compat re-exports: tests import these symbols from `api.main`
# (test_api_main: limiter; test_bug122: REQUEST_NUMBER_PATTERN; test_pr16 &
# test_health_outbox: prometheus_metrics/outbox_health; test_media_upload:
# monkeypatches `api_main.httpx`/`api_main.settings` on the shared objects).
# Keeping them re-exported preserves the public module surface (DoD: route
# tests unchanged).
import httpx  # noqa: E402,F401
from uk_management_bot.api.routes.health import (  # noqa: E402,F401
    require_health_token,
    outbox_health,
    prometheus_metrics,
    _compute_outbox_metrics,
)
from uk_management_bot.api.routes.media_proxy import (  # noqa: E402,F401
    REQUEST_NUMBER_PATTERN,
    FileCategories,
    _sniff_media_mime,
)
from uk_management_bot.api.routes.announcements import get_announcements  # noqa: E402,F401
