from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict

_DEFAULT_SESSION_SECRET = "dev-session-secret-change-me"
_DEFAULT_SERVICE_TOKEN = "dev-service-token-change-me"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="RESOURCE_", env_file=".env", extra="ignore")

    app_name: str = "resource-accounting-api"
    # A12-P3-01: по умолчанию прод — встроенные dev-секреты не пройдут fail-fast;
    # локальная разработка и тесты задают RESOURCE_ENVIRONMENT=development явно.
    environment: str = "production"
    database_url: str = "postgresql+psycopg2://resource:resource@localhost:5544/resource_accounting"

    # Signing key for the httpOnly session cookie
    session_secret: str = _DEFAULT_SESSION_SECRET
    session_cookie_name: str = "resource_session"
    # AUD7-SEC-03 (решение владельца 2026-11-05): окно отзыва = TTL сессии. Снятая
    # в УК роль или блокировка перестаёт действовать здесь не позже чем через час:
    # фронт на 401 молча перевыпускает сессию через UK, и тот уже проверяет права.
    session_ttl_seconds: int = 3600
    cookie_secure: bool = False  # True in production (HTTPS only)

    # Service-to-service token: UK backend uses it to mint launch tickets
    service_token: str = _DEFAULT_SERVICE_TOKEN
    ticket_ttl_seconds: int = 60

    # Dev-only login endpoint (POST /v1/auth/dev-login); must be off in production
    dev_auth_enabled: bool = True

    # CORS: origin of the resource frontend (and UK during local dev)
    cors_origins: str = "http://localhost:5273"

    # Embedding parent for CSP frame-ancestors
    frame_ancestor: str = "https://infrasafe.uz"

    business_timezone: str = "Asia/Tashkent"

    # Rate limiting (SEC-04). Disabled in development to keep the test suite fast.
    rate_limit_enabled: bool = False

    # AUD6-P2-17: за edge-nginx TCP-peer один на всех — бакет считается по
    # X-Real-IP, но заголовку верим только когда peer входит в этот allowlist
    # (IP/CIDR через запятую). Пусто = заголовок принимается как есть
    # (инвариант прода: edge перезаписывает его, host-порт наружу не открыт).
    rate_limit_trusted_proxies: str = ""

    # AUD6-P2-06: все хендлеры — sync `def`, starlette гоняет их в thread-пуле
    # (~40 потоков); дефолтный пул SQLAlchemy (5+10) исчерпывается раньше
    # потоков и даёт QueuePool timeout под нагрузкой.
    db_pool_size: int = 15
    db_max_overflow: int = 25

    # AUD7-COR-03 hardening (сек-ревью H-1/M-3): писатель, ждущий блокировку
    # периода, сдаётся через столько мс (55P03 → 409 period_busy), а не висит
    # на воркере thread-пула; 0 = ждать бесконечно.
    lock_timeout_ms: int = 5000

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def is_development(self) -> bool:
        return self.environment == "development"

    def validate_for_environment(self) -> None:
        """Fail-fast in non-development: refuse to boot with insecure defaults (SEC-01)."""
        if self.is_development:
            return
        problems: list[str] = []
        if self.session_secret == _DEFAULT_SESSION_SECRET:
            problems.append("RESOURCE_SESSION_SECRET is still the built-in default")
        if self.service_token == _DEFAULT_SERVICE_TOKEN:
            problems.append("RESOURCE_SERVICE_TOKEN is still the built-in default")
        if self.dev_auth_enabled:
            problems.append("RESOURCE_DEV_AUTH_ENABLED must be false outside development")
        if not self.cookie_secure:
            problems.append("RESOURCE_COOKIE_SECURE must be true outside development")
        if problems:
            raise RuntimeError(
                f"Insecure configuration for environment={self.environment!r}: "
                + "; ".join(problems)
            )


@lru_cache
def get_settings() -> Settings:
    return Settings()
