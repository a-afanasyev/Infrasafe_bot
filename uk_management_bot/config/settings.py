"""Конфигурация приложения (AUD5-ARCH-6: конструктор вместо тела класса).

Env читается и валидируется в ``Settings.__init__`` — класс можно
инстанцировать повторно (тесты, изолированные окружения), «прод-гейты»
исполняются при каждом конструировании. Модульный синглтон
``settings = Settings()`` внизу сохраняет прежний контракт import-time
fail-fast: сервис с битым конфигом не поднимается вовсе.

Полный переезд на pydantic-settings ОТКЛОНЁН осознанно (2026-09-01): файл —
SSOT конфигурации четырёх сервисов с точными текстами fail-fast-ошибок,
завязанных на деплой-preflight и тесты; смена библиотеки меняет семантику
мутирования/монкипатчинга при нулевой продуктовой отдаче. Цели пункта
(env не на import-е класса, без ValueError в class-body, мутация
BOT_USERNAME — инстансная) достигаются конструктором.
"""
import os
import ipaddress
import logging
from datetime import datetime, timezone
from typing import Optional
from zoneinfo import ZoneInfo
from dotenv import load_dotenv
from pathlib import Path
from urllib.parse import urlparse

# Загружаем переменные окружения
load_dotenv()

# Local / internal hostnames for which plaintext http is acceptable (dev & test
# stubs, trusted-network services). The SEC-063 risk is plaintext to a *public*
# host, not to loopback / docker-internal.
_LOCAL_HOSTNAMES = {"localhost", "host.docker.internal"}

# Database: абсолютный путь по умолчанию, чтобы запуск из любого каталога
# (два уровня вверх от config/ → корень проекта).
_DEFAULT_DB_PATH = Path(__file__).resolve().parents[2] / "uk_management.db"


def _is_local_host(host: str) -> bool:
    h = (host or "").lower()
    if h in _LOCAL_HOSTNAMES or h.endswith(".local") or h.endswith(".internal"):
        return True
    try:
        ip = ipaddress.ip_address(h)
        return ip.is_loopback or ip.is_private or ip.is_link_local
    except ValueError:
        return False


ACCOUNTING_MODES = ("off", "prepare", "live")
ACCOUNTING_TOKEN_MIN_LENGTH = 32
#: Подписанты печатных форм учёта (4.4): ФИО по должности, комиссия — списком.
ACCOUNTING_SIGNER_KEYS = ("director", "accountant", "storekeeper", "engineer")


def _form_signers(raw: str) -> dict:
    """`ACCOUNTING_FORM_SIGNERS` — JSON `{"director": "ФИО", ..., "commission": ["ФИО", ...]}`; пусто — без ФИО."""
    import json

    if not raw.strip():
        return {}
    data = json.loads(raw)
    ok = isinstance(data, dict) and all(
        (key in ACCOUNTING_SIGNER_KEYS and isinstance(value, str) and len(value) <= 200)
        or (key == "commission" and isinstance(value, list) and len(value) <= 10
            and all(isinstance(name, str) and len(name) <= 200 for name in value))
        for key, value in data.items())
    if not ok:
        raise ValueError(f"ACCOUNTING_FORM_SIGNERS: ключи {ACCOUNTING_SIGNER_KEYS} — строки, commission — список строк")
    return data


def _require_safe_outbound_url(name: str, url: str) -> None:
    """SEC-063: outbound InfraSafe URLs must be http(s) with a real host, and
    plaintext http is tolerated only for local/internal targets.

    A misconfigured or injected env value (wrong scheme, no host, or plaintext
    http to a public host) would otherwise silently redirect our HMAC-signed
    webhook payloads / reconciliation polls to an arbitrary or eavesdroppable
    target. Empty is allowed — the integration is simply unconfigured; we only
    validate a URL that is actually set.
    """
    if not url:
        return
    parsed = urlparse(url)
    host = parsed.hostname
    if parsed.scheme not in ("http", "https") or not host:
        raise ValueError(
            f"{name} must be an http(s) URL with a host "
            f"(got scheme='{parsed.scheme}', host='{host or ''}')"
        )
    if parsed.scheme == "http" and not _is_local_host(host):
        raise ValueError(
            f"{name} must use https for non-local hosts (got plaintext http to '{host}')"
        )


def _parse_utc_datetime(name: str, raw: str) -> Optional[datetime]:
    """ISO 8601 → aware datetime (без зоны = UTC); пусто → None. Мусор роняет
    старт: молча проигнорированная дата включила бы правило не с того момента."""
    raw = raw.strip()
    if not raw:
        return None
    try:
        value = datetime.fromisoformat(raw)
    except ValueError:
        raise ValueError(f"{name} must be ISO 8601 datetime, got {raw!r}") from None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


class Settings:
    # ── Константы (не env): общие для всех инстансов ────────────────────
    # AUD5-SEC-NEW-3: HS256 подписывает секретом произвольной длины, короткий
    # брутфорсится оффлайн по перехваченному токену. 32 — тот же порог, что у
    # ADMIN_PASSWORD-гейта ниже.
    JWT_SECRET_MIN_LENGTH = 32

    # ARCH-010: allowlist неизменяемого идентификатора инсталляции.
    _ALLOWED_SOURCE_INSTANCES = {"profk", "infrasafe", "dev"}

    # User Roles. Включает канонические роли модуля контроля доступа
    # (access_control, ТЗ §3.2): system_admin, security_operator. Синхронно с
    # utils/constants.USER_ROLES и enum UserRole (parity-тест
    # tests/test_roles_parity.py).
    USER_ROLES = [
        "applicant",
        "executor",
        "manager",
        "inspector",
        "dispatcher",
        "system_admin",
        "security_operator",
    ]

    # Languages
    SUPPORTED_LANGUAGES = ["ru", "uz", "uz_cyrl"]

    def __init__(self) -> None:
        # Секции инициализации вызываются строго по порядку: внутри них живут
        # и гейты (ADMIN_PASSWORD, JWT, OUTBOX, DISPLAY_TZ), чей порядок —
        # контракт (тесты и деплой-preflight матчат первую ошибку).
        self._init_core()
        self._init_admin_and_secrets()
        self._init_redis_and_cors()
        self._init_infrasafe()
        self._init_services()
        self._init_photo_rules()
        self._init_accounting()
        if not self.DEBUG:
            self._validate_production()

    def _init_photo_rules(self) -> None:
        """Фотофиксация (правило N2, «Материалы v2» этап 0).

        Без флага «Выполнена» не требует фото (прежнее поведение). С флагом
        канон отказывает в EXECUTOR_COMPLETE / MANAGER_COMPLETE без фото «до»
        и «после». PHOTO_RULES_FROM — момент включения (ISO 8601, без зоны =
        UTC): заявке, взятой в работу раньше, фото «до» не нужно (Р27).
        Пусто — «до» требуется всем. Одинаково для бота и API."""
        self.PHOTO_RULES_ENABLED = os.getenv("PHOTO_RULES_ENABLED", "False").lower() == "true"
        self.PHOTO_RULES_FROM = _parse_utc_datetime(
            "PHOTO_RULES_FROM", os.getenv("PHOTO_RULES_FROM", ""))

    def _init_accounting(self) -> None:
        """Учёт материалов («Материалы v2»): режим и адрес сервиса учёта.

        ACCOUNTING_MODE: off — снаружи ничего не видно (`/api/v2/accounting` → 404);
        prepare — панель со справочниками, приход и списание закрыты; live — всё.
        Одинаково для бота и API. Токен живёт только на бэкенде; пусто при
        включённом режиме → прокси отвечает 503 (fail-closed)."""
        mode = os.getenv("ACCOUNTING_MODE", "off").strip().lower() or "off"
        if mode not in ACCOUNTING_MODES:
            raise ValueError(f"ACCOUNTING_MODE must be one of {ACCOUNTING_MODES} (got '{mode}')")
        self.ACCOUNTING_MODE = mode
        # Бухгалтерия (этап 4): правила проводок, пересборка, регистры. Только API.
        self.ACCOUNTING_LEDGER_ENABLED = os.getenv("ACCOUNTING_LEDGER_ENABLED", "False").lower() == "true"
        self.ACCOUNTING_FORM_SIGNERS = _form_signers(os.getenv("ACCOUNTING_FORM_SIGNERS", ""))
        self.ACCOUNTING_SERVICE_URL = os.getenv(
            "ACCOUNTING_SERVICE_URL", "http://accounting-api.internal:8102/v1")
        self.ACCOUNTING_SERVICE_TOKEN = os.getenv("ACCOUNTING_SERVICE_TOKEN", "")
        if self.ACCOUNTING_SERVICE_TOKEN and len(self.ACCOUNTING_SERVICE_TOKEN) < ACCOUNTING_TOKEN_MIN_LENGTH:
            # Сервис с таким токеном не стартует — понятная ошибка здесь вместо 503.
            raise ValueError(f"ACCOUNTING_SERVICE_TOKEN must contain at least {ACCOUNTING_TOKEN_MIN_LENGTH} characters")
        _require_safe_outbound_url("ACCOUNTING_SERVICE_URL", self.ACCOUNTING_SERVICE_URL)

    def _init_core(self) -> None:
        # ── Telegram Bot ────────────────────────────────────────────────
        self.BOT_TOKEN = os.getenv("BOT_TOKEN")
        # BOT_USERNAME: no hardcoded default. Real value is token-derived and
        # must be validated at startup (see main.py — getMe()/BOT_USERNAME
        # check). If unset, main.py populates САМ ИНСТАНС dynamically from
        # Telegram getMe() and logs a loud ERROR so the operator knows .env is
        # missing the value (BUG-BOT-001).
        self.BOT_USERNAME = os.getenv("BOT_USERNAME")
        self.TELEGRAM_CHANNEL_ID = os.getenv("TELEGRAM_CHANNEL_ID")
        # Приветствие онбординга жителя (несекретно, своё на площадку):
        # «…для жителей ЖК <имя>» и подпись «С уважением, <УК>». Пусто —
        # без имени ЖК / подпись по умолчанию из локали.
        self.RESIDENTIAL_COMPLEX_NAME: str = os.getenv("RESIDENTIAL_COMPLEX_NAME", "").strip()
        self.MANAGEMENT_COMPANY_NAME: str = os.getenv("MANAGEMENT_COMPANY_NAME", "").strip()

        self.DATABASE_URL = os.getenv(
            "DATABASE_URL",
            f"sqlite:///{_DEFAULT_DB_PATH}",  # будет вида sqlite:////absolute/path
        )

        # DEAD-13 (PR-8): GOOGLE_SHEETS_* флаги удалены вместе с sheets_utils.

        # ── Application ────────────────────────────────────────────────
        self.DEBUG = os.getenv("DEBUG", "False").lower() == "true"
        self.LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")
        self.SENTRY_DSN = os.getenv("SENTRY_DSN", "")

        # SEC-064: optional bearer token gating operational health endpoints
        # (/api/health/outbox, /api/health/ratelimit). Empty by default = open
        # (dev + until ops sets it). Liveness probes stay open regardless.
        self.HEALTH_METRICS_TOKEN = os.getenv("HEALTH_METRICS_TOKEN", "")

    def _init_admin_and_secrets(self) -> None:
        # ── Admin ──────────────────────────────────────────────────────
        self.ADMIN_USER_IDS = [
            int(x.strip()) for x in os.getenv("ADMIN_USER_IDS", "").split(",") if x.strip()
        ]
        self.ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD")

        # Проверка безопасности: дефолтный пароль запрещен в production
        if not self.ADMIN_PASSWORD:
            if not self.DEBUG:
                raise ValueError("ADMIN_PASSWORD must be set in production environment")
            else:
                self.ADMIN_PASSWORD = "dev_password_change_me"  # Только для разработки
        elif self.ADMIN_PASSWORD == "12345":
            raise ValueError("Default ADMIN_PASSWORD '12345' is not allowed. Please set a strong password.")

        # A9-P2-4: команда /admin (любой аккаунт + общий ADMIN_PASSWORD → manager)
        # выключена по умолчанию; в прод-конфигах НЕ задаётся. Включать временно —
        # только для первичной настройки (заведение первого менеджера) и локалки.
        self.ADMIN_COMMAND_ENABLED = os.getenv("ADMIN_COMMAND_ENABLED", "false").lower() == "true"

        # Отключённые (серые) inline-кнопки Bot API 10.3 в карточке заявки менеджера.
        # ВЫКЛЮЧЕНО по умолчанию: клиент Telegram, не знающий этого типа кнопки,
        # показывает ВСЁ сообщение «неподдерживаемым» — без текста и остальных
        # кнопок (живая проверка 2026-11-19; цвет и copy_text деградируют мягко).
        # Включать, только когда у всех менеджеров площадки обновлён Telegram.
        self.BOT_DISABLED_BUTTONS = os.getenv("BOT_DISABLED_BUTTONS", "false").lower() == "true"

        # ── Invites ────────────────────────────────────────────────────
        self.INVITE_SECRET = os.getenv("INVITE_SECRET")
        if not self.INVITE_SECRET and not self.DEBUG:
            raise ValueError("INVITE_SECRET must be set in production environment for secure invite tokens")

        # JWT signing secret. SEC-02: MUST be its own secret — never reuse
        # INVITE_SECRET as the JWT key (key separation across cryptographic
        # purposes). Required explicitly in production; no fallback.
        self.JWT_SECRET = os.getenv("JWT_SECRET")
        if not self.JWT_SECRET and not self.DEBUG:
            raise ValueError(
                "JWT_SECRET must be set in production environment "
                "(separate from INVITE_SECRET — no fallback)"
            )
        if self.JWT_SECRET and not self.DEBUG and len(self.JWT_SECRET) < self.JWT_SECRET_MIN_LENGTH:
            raise ValueError(
                f"JWT_SECRET too short ({len(self.JWT_SECRET)} chars): "
                f"minimum {self.JWT_SECRET_MIN_LENGTH} in production"
            )

        # ARCH-107: graceful-ротация JWT_SECRET той же формой, что webhook-секреты
        # (§4.4/R-18). Процедура → .claude/skills/uk-deploy/SKILL.md.
        self.JWT_SECRET_NEXT = os.getenv("JWT_SECRET_NEXT", "")
        self.JWT_USE_NEXT_SECRET = os.getenv("JWT_USE_NEXT_SECRET", "false").lower() == "true"
        if (
            self.JWT_SECRET_NEXT and not self.DEBUG
            and len(self.JWT_SECRET_NEXT) < self.JWT_SECRET_MIN_LENGTH
        ):
            raise ValueError(
                f"JWT_SECRET_NEXT too short ({len(self.JWT_SECRET_NEXT)} chars): "
                f"minimum {self.JWT_SECRET_MIN_LENGTH} in production"
            )
        # Флаг без ключа — молчаливый провал ротации (подписант «переключился» в
        # никуда и тихо остался на старом ключе). Ловим на старте, а не в проде.
        if self.JWT_USE_NEXT_SECRET and not self.JWT_SECRET_NEXT:
            raise ValueError("JWT_USE_NEXT_SECRET=true requires JWT_SECRET_NEXT to be set")

        # ARCH-010: неизменяемый идентификатор инсталляции — левая часть
        # UUIDv5-name исходящих вебхуков (services/webhook_sender.py). Менять
        # НЕЛЬЗЯ: смена значения меняет все будущие event_id и ломает дедуп
        # InfraSafe. "dev" — только локалка/CI.
        self.OUTBOX_SOURCE_INSTANCE = os.getenv("OUTBOX_SOURCE_INSTANCE")
        if self.OUTBOX_SOURCE_INSTANCE:
            # Непустое значение проверяется по allowlist всегда — и при DEBUG.
            if self.OUTBOX_SOURCE_INSTANCE not in self._ALLOWED_SOURCE_INSTANCES:
                raise ValueError(
                    "OUTBOX_SOURCE_INSTANCE must be one of profk|infrasafe|dev"
                )
        elif self.DEBUG:
            self.OUTBOX_SOURCE_INSTANCE = "dev"
        else:
            raise ValueError(
                "OUTBOX_SOURCE_INSTANCE must be set in production environment "
                "(profk|infrasafe)"
            )

        # ARCH-137 (B1): зона ПОКАЗА — свойство развёртывания, одна на систему.
        # UTC остаётся внутренним контрактом (хранение/рантайм/логи).
        self.DISPLAY_TZ = os.getenv("DISPLAY_TZ", "Asia/Tashkent")
        try:
            ZoneInfo(self.DISPLAY_TZ)
        except Exception as _tz_exc:
            raise ValueError(
                f"DISPLAY_TZ is not a valid IANA zone: {self.DISPLAY_TZ!r}"
            ) from _tz_exc

    def _init_redis_and_cors(self) -> None:
        # Rate limiting для /join команды
        self.JOIN_RATE_LIMIT_WINDOW = int(os.getenv("JOIN_RATE_LIMIT_WINDOW", "600"))  # 10 минут
        self.JOIN_RATE_LIMIT_MAX = int(os.getenv("JOIN_RATE_LIMIT_MAX", "3"))  # 3 попытки

        # Redis для rate limiting в production
        self.REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
        self.FRONTEND_URL: str = os.getenv("FRONTEND_URL", "")
        # Empty by default so REDIS_PUBSUB_URL_RESOLVED can derive auth from
        # REDIS_URL. Set explicitly only for a separate Redis instance.
        self.REDIS_PUBSUB_URL: str = os.getenv("REDIS_PUBSUB_URL", "")
        self.USE_REDIS_RATE_LIMIT = os.getenv("USE_REDIS_RATE_LIMIT", "False").lower() == "true"

        # CORS origins (plan §4.1, §7.1). Comma-separated env list overrides
        # defaults. Defaults must include web.telegram.org or Telegram Login
        # Widget breaks.
        self.CORS_ORIGINS = [
            o.strip()
            for o in os.getenv(
                "CORS_ORIGINS",
                "https://infrasafe.uz,https://infrasafe.aisolutions.uz,https://web.telegram.org",
            ).split(",")
            if o.strip()
        ]

    def _init_infrasafe(self) -> None:
        # ── InfraSafe webhook integration (UK -> InfraSafe) ────────────
        self.INFRASAFE_WEBHOOK_ENABLED = os.getenv("INFRASAFE_WEBHOOK_ENABLED", "false").lower() == "true"
        self.INFRASAFE_WEBHOOK_URL = os.getenv("INFRASAFE_WEBHOOK_URL", "")
        self.INFRASAFE_WEBHOOK_SECRET = os.getenv("INFRASAFE_WEBHOOK_SECRET", "")
        # Secret rotation (plan §4.4, R-18).
        self.INFRASAFE_WEBHOOK_SECRET_NEXT = os.getenv("INFRASAFE_WEBHOOK_SECRET_NEXT", "")
        self.INFRASAFE_USE_NEXT_SECRET = os.getenv("INFRASAFE_USE_NEXT_SECRET", "false").lower() == "true"
        self.INFRASAFE_WEBHOOK_TIMEOUT = int(os.getenv("INFRASAFE_WEBHOOK_TIMEOUT", "10"))
        self.INFRASAFE_WEBHOOK_MAX_RETRIES = int(os.getenv("INFRASAFE_WEBHOOK_MAX_RETRIES", "31"))
        # PR-5 claim/lease-доставка outbox. Инвариант: LEASE >= BATCH × TIMEOUT × 2.
        self.INFRASAFE_OUTBOX_CLAIM_BATCH = int(os.getenv("INFRASAFE_OUTBOX_CLAIM_BATCH", "10"))
        self.INFRASAFE_OUTBOX_CONCURRENCY = int(os.getenv("INFRASAFE_OUTBOX_CONCURRENCY", "5"))
        self.INFRASAFE_OUTBOX_LEASE_SECONDS = int(os.getenv("INFRASAFE_OUTBOX_LEASE_SECONDS", "200"))

        # InfraSafe -> UK webhook receiver (plan §4.4). Verifier accepts
        # OLD || NEW for grace-window swaps (ARCH-08: api/webhooks/).
        self.UK_WEBHOOK_SECRET = os.getenv("UK_WEBHOOK_SECRET", "")
        self.UK_WEBHOOK_SECRET_NEXT = os.getenv("UK_WEBHOOK_SECRET_NEXT", "")
        # FIX-007 Phase 2: sentinel telegram_id системного пользователя
        # inbound-алертов (seeded by migration 009). Telegram never issues id 0.
        self.INFRASAFE_SYSTEM_USER_TELEGRAM_ID = int(os.getenv("INFRASAFE_SYSTEM_USER_TELEGRAM_ID", "0"))

        # ARCH-114: request inventory reconciliation.
        self.INFRASAFE_REQUESTS_INVENTORY_URL = os.getenv("INFRASAFE_REQUESTS_INVENTORY_URL", "")
        self.RECONCILE_REQUESTS_ENABLED = os.getenv("RECONCILE_REQUESTS_ENABLED", "false").lower() == "true"
        # A12-09 (решение владельца 2026-12-08): сроки хранения. Первый выпуск —
        # режим подсчёта; удаление включается отдельным решением (RETENTION_DRY_RUN=false).
        self.RETENTION_DRY_RUN = os.getenv("RETENTION_DRY_RUN", "true").lower() != "false"
        self.RETENTION_NOTIFICATIONS_DAYS = int(os.getenv("RETENTION_NOTIFICATIONS_DAYS", "365"))
        self.RETENTION_REQUESTS_YEARS = int(os.getenv("RETENTION_REQUESTS_YEARS", "5"))
        self.FSM_TTL_DAYS = int(os.getenv("FSM_TTL_DAYS", "7"))
        # ARCH-114 (H-4): shared secret for the inventory endpoint's
        # service-token gate. Dormant by default — empty means no header.
        self.INFRASAFE_INVENTORY_TOKEN = os.getenv("INFRASAFE_INVENTORY_TOKEN", "")

    def _init_services(self) -> None:
        # ── Media Service ──────────────────────────────────────────────
        # ⚠ Дефолт — ЛОКАЛЬНАЯ разработка (uvicorn на 8001). В compose значение
        # приходит явно и другое: `http://media-service:8000` (docker-compose.yml,
        # сервис api) — расхождение осознанное, дефолт в контейнерах не
        # используется (AUD5-ARCH-6: раньше это нигде не было записано).
        self.MEDIA_SERVICE_URL = os.getenv("MEDIA_SERVICE_URL", "http://localhost:8001")
        self.MEDIA_SERVICE_TIMEOUT = int(os.getenv("MEDIA_SERVICE_TIMEOUT", "30"))
        self.MEDIA_SERVICE_ENABLED = os.getenv("MEDIA_SERVICE_ENABLED", "True").lower() == "true"
        # Accept either MEDIA_SERVICE_API_KEY (API-specific) or MEDIA_API_KEY
        # (shared with the bot side) — both deployments use one key per env.
        self.MEDIA_SERVICE_API_KEY = os.getenv("MEDIA_SERVICE_API_KEY") or os.getenv("MEDIA_API_KEY", "")

        # ── Resource Accounting (внешний «Учёт ресурсов УК») ───────────
        # RESOURCE_SERVICE_TOKEN живёт только на бэкенде и НЕ уходит в браузер.
        # Пусто = интеграция выключена (эндпоинт ticket отвечает 503 fail-closed).
        self.RESOURCE_SERVICE_URL = os.getenv("RESOURCE_SERVICE_URL", "https://resources-api.infrasafe.uz/v1")
        self.RESOURCE_SERVICE_TOKEN = os.getenv("RESOURCE_SERVICE_TOKEN", "")
        self.PAYMENT_SERVICE_URL = os.getenv("PAYMENT_SERVICE_URL", "http://payment-api.internal:8101/v1")
        self.PAYMENT_SERVICE_TOKEN = os.getenv("PAYMENT_SERVICE_TOKEN", "")

        # ── Work reports (visual before/after board) ───────────────────
        self.WORK_REPORTS_ENABLED = os.getenv("WORK_REPORTS_ENABLED", "False").lower() == "true"
        self.PUBLIC_MEDIA_MAX_BYTES = int(os.getenv("PUBLIC_MEDIA_MAX_BYTES", str(8 * 1024 * 1024)))

        # ── Elevators (модуль «Лифты», Ф3a) ────────────────────────────
        # DARK-гейт: роутер /api/v2/elevators смонтирован всегда, но отвечает
        # единым 404 пока флаг выключен (паттерн WORK_REPORTS_ENABLED).
        self.ELEVATORS_ENABLED = os.getenv("ELEVATORS_ENABLED", "False").lower() == "true"

        # ── Cleaning (модуль «Уборка») ─────────────────────────────────
        # DARK-гейт: без флага роутеры /api/v2/cleaning и /api/v2/public/cleaning
        # отвечают 404, задания планировщика не регистрируются, ветка «фото от
        # уборщицы» в боте не срабатывает. Одинаково для бота и API.
        self.CLEANING_ENABLED = os.getenv("CLEANING_ENABLED", "False").lower() == "true"

        # ── Паспорт дома (форма №3824) ─────────────────────────────────
        # DARK-гейт: без флага роутер /api/v2/passports отвечает 404. Область и
        # район — первые две строки адреса формы (пункт 1.1): в справочнике
        # домов их нет, на площадке они одни на все дома. Несекретные.
        self.PASSPORT_ENABLED = os.getenv("PASSPORT_ENABLED", "False").lower() == "true"
        self.PASSPORT_REGION: str = os.getenv("PASSPORT_REGION", "").strip()
        self.PASSPORT_DISTRICT: str = os.getenv("PASSPORT_DISTRICT", "").strip()

        # ── Group Intake (выделенный бот, план rev.3) ──────────────────
        # Классификация «заявка/нет» — Anthropic API (structured outputs),
        # модель — pinned snapshot. Ключ и токен — ТОЛЬКО из Doppler.
        self.GROUP_INTAKE_ENABLED = os.getenv("GROUP_INTAKE_ENABLED", "false").lower() == "true"
        self.GROUP_INTAKE_BOT_TOKEN = os.getenv("GROUP_INTAKE_BOT_TOKEN", "")
        self.ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
        self.GROUP_INTAKE_MODEL = os.getenv("GROUP_INTAKE_MODEL", "claude-haiku-4-5-20251001")
        self.GROUP_INTAKE_LLM_TIMEOUT = float(os.getenv("GROUP_INTAKE_LLM_TIMEOUT", "8.0"))
        self.GROUP_INTAKE_MIN_CONFIDENCE = float(os.getenv("GROUP_INTAKE_MIN_CONFIDENCE", "0.6"))
        self.GROUP_INTAKE_LLM_PER_MINUTE = int(os.getenv("GROUP_INTAKE_LLM_PER_MINUTE", "6"))
        # Через сколько секунд бот удаляет своё приглашение «зарегистрируйтесь»
        # из группы (решение владельца 2026-12-04); 0 — не удалять. Потолок —
        # сутки: бот вправе удалять свои сообщения 48 ч, а `inf` оставил бы
        # таймеры висеть до рестарта.
        self.GROUP_INTAKE_INVITE_TTL = min(
            max(float(os.getenv("GROUP_INTAKE_INVITE_TTL", "600")), 0.0), 86400.0
        )
        # A11-CODE-02: глобальный бюджет LLM-вызовов news-watch (все воркеры API), в минуту.
        self.NEWS_WATCH_LLM_PER_MINUTE = int(os.getenv("NEWS_WATCH_LLM_PER_MINUTE", "20"))
        # A12-P3-01: общий бюджет вызовов модели колл-центра (подсказка адреса + проверка).
        self.CALLCENTER_LLM_PER_MINUTE = int(os.getenv("CALLCENTER_LLM_PER_MINUTE", "30"))
        # A12-P3-01: бюджет вызовов модели ИИ-менеджера (триаж заявок).
        self.AI_MANAGER_LLM_PER_MINUTE = int(os.getenv("AI_MANAGER_LLM_PER_MINUTE", "30"))
        # Окно DM менеджерам о новостях на одобрение (флуд источника ≠ шторм уведомлений).
        self.NEWS_WATCH_NOTIFY_PER_MINUTE = int(os.getenv("NEWS_WATCH_NOTIFY_PER_MINUTE", "5"))

        # ── ИИ-менеджер заявок (режим mode="ai" автоменеджера) ───────────
        # DARK-гейт: без флага режим "ai" не принимается API/ботом, job SLA не
        # регистрируется. Общий ANTHROPIC_API_KEY с Group Intake (Doppler).
        # Фича опциональная: флаг без ключа — предупреждение и принудительное
        # выключение, НЕ падение старта (в отличие от GROUP_INTAKE_ENABLED).
        self.AI_MANAGER_ENABLED = os.getenv("AI_MANAGER_ENABLED", "false").lower() == "true"
        self.AI_MANAGER_MODEL = os.getenv("AI_MANAGER_MODEL", "claude-sonnet-5-5")
        self.AI_MANAGER_EFFORT = os.getenv("AI_MANAGER_EFFORT", "low")
        self.AI_MANAGER_LLM_TIMEOUT = float(os.getenv("AI_MANAGER_LLM_TIMEOUT", "8.0"))
        # ИИ-разбор «Топ-10 проблем» аналитики (тот же гейт AI_MANAGER_ENABLED):
        # редкий длинный вызов по всем заявкам периода — модель сильнее, effort выше.
        self.AI_PROBLEMS_MODEL = os.getenv("AI_PROBLEMS_MODEL", "claude-opus-5-5")
        self.AI_PROBLEMS_EFFORT = os.getenv("AI_PROBLEMS_EFFORT", "high")
        self.AI_PROBLEMS_LLM_TIMEOUT = float(os.getenv("AI_PROBLEMS_LLM_TIMEOUT", "600"))
        # Ограничения запусков (лимит в сутки, интервалы, выключатели) — в конфиге
        # ИИ `ai.problems`, страница «Правила ИИ»; здесь только деплой-уровень.
        # ── Мониторинг отключений (news-watch, фаза 3 ИИ-менеджера) ──────
        # DARK-гейт API-роутера /api/v2/news-watch (единый 404 без флага).
        # Сервисный токен юзербота news_watcher — ТОЛЬКО Doppler; пустой токен
        # при включённом флаге = inbox/sources отвечают 401 (fail-closed).
        self.NEWS_WATCH_ENABLED = os.getenv("NEWS_WATCH_ENABLED", "false").lower() == "true"
        self.NEWS_WATCH_SERVICE_TOKEN = os.getenv("NEWS_WATCH_SERVICE_TOKEN", "")
        self.NEWS_WATCH_MODEL = os.getenv("NEWS_WATCH_MODEL", self.AI_MANAGER_MODEL)
        self.NEWS_WATCH_LLM_TIMEOUT = float(os.getenv("NEWS_WATCH_LLM_TIMEOUT", "15.0"))
        if self.AI_MANAGER_ENABLED and not self.ANTHROPIC_API_KEY:
            logging.getLogger(__name__).warning(
                "AI_MANAGER_ENABLED without ANTHROPIC_API_KEY — AI manager forced off"
            )
            self.AI_MANAGER_ENABLED = False

    def _validate_production(self) -> None:
        """Прод-гейты (DEBUG=False). Порядок и тексты — контракт: на них
        завязаны деплой-preflight и тесты fail-fast."""
        if not self.BOT_TOKEN:
            raise ValueError("BOT_TOKEN must be set in environment variables")
        if self.DATABASE_URL.startswith("sqlite"):
            raise ValueError("SQLite is not allowed in production (DEBUG=False). Use PostgreSQL.")
        # SEC-083: ADMIN_PASSWORD strength. Password is used VERBATIM
        # (secrets.compare_digest, no URL-decoding) — do NOT unquote() here.
        if self.ADMIN_PASSWORD:
            if len(self.ADMIN_PASSWORD) < 16:
                raise ValueError("ADMIN_PASSWORD must be at least 16 characters in production")
            if len(set(self.ADMIN_PASSWORD)) < 8:
                raise ValueError("ADMIN_PASSWORD is too weak: needs at least 8 distinct characters")
        if self.JWT_SECRET and self.INVITE_SECRET and self.JWT_SECRET == self.INVITE_SECRET:
            raise ValueError("JWT_SECRET and INVITE_SECRET must be different in production")
        # ARCH-107: те же правила разделения ключей для ротационного NEXT.
        if self.JWT_SECRET_NEXT and self.INVITE_SECRET and self.JWT_SECRET_NEXT == self.INVITE_SECRET:
            raise ValueError("JWT_SECRET_NEXT and INVITE_SECRET must be different in production")
        # NEXT == primary — ротация-«пустышка»: окно «выглядит открытым», а
        # ключ фактически не меняется. Ошибка процедуры, не рабочее состояние.
        if self.JWT_SECRET_NEXT and self.JWT_SECRET_NEXT == self.JWT_SECRET:
            raise ValueError("JWT_SECRET_NEXT must differ from JWT_SECRET (rotation would be a no-op)")
        if not self.REDIS_URL or "redis://" not in self.REDIS_URL:
            raise ValueError("Valid REDIS_URL required in production")
        # Group Intake: включённый флаг без токена/ключа/Redis —
        # конфигурационная ошибка. Флаг приходит ТОЛЬКО сервису
        # group-intake-bot — app/api/migrate его не видят.
        if self.GROUP_INTAKE_ENABLED and not self.GROUP_INTAKE_BOT_TOKEN:
            raise ValueError("GROUP_INTAKE_ENABLED requires GROUP_INTAKE_BOT_TOKEN (Doppler)")
        if self.GROUP_INTAKE_ENABLED and self.GROUP_INTAKE_BOT_TOKEN == self.BOT_TOKEN:
            raise ValueError(
                "GROUP_INTAKE_BOT_TOKEN must differ from BOT_TOKEN — "
                "two pollers on one token fight over getUpdates"
            )
        if self.GROUP_INTAKE_ENABLED and not self.ANTHROPIC_API_KEY:
            raise ValueError("GROUP_INTAKE_ENABLED requires ANTHROPIC_API_KEY (Doppler)")
        if self.GROUP_INTAKE_ENABLED and not self.REDIS_URL:
            raise ValueError("GROUP_INTAKE_ENABLED requires REDIS_URL (pending candidates)")
        # SEC-124: в проде redis-URI обязан нести credentials — выпавший из
        # конфига REDIS_PASSWORD тихо даёт redis БЕЗ auth. Требование только к
        # ОБЩЕМУ redis: джоба `migrate` намеренно без REDIS_URL и остаётся на
        # localhost-дефолте (к redis не подключается).
        _redis_authority = self.REDIS_URL.split("://", 1)[1].split("/", 1)[0]
        _redis_host = _redis_authority.rsplit("@", 1)[-1].rsplit(":", 1)[0].strip("[]")
        if _redis_host not in ("localhost", "127.0.0.1", "::1") and "@" not in _redis_authority:
            raise ValueError(
                "REDIS_URL must carry credentials in production "
                "(redis://:<password>@host:port/db) — empty REDIS_PASSWORD "
                "silently yields an unauthenticated redis"
            )
        # SEC-063: outbound InfraSafe URLs must be http(s) with a host, and
        # plaintext http only for local/internal targets.
        _require_safe_outbound_url("INFRASAFE_WEBHOOK_URL", self.INFRASAFE_WEBHOOK_URL)
        _require_safe_outbound_url("INFRASAFE_REQUESTS_INVENTORY_URL", self.INFRASAFE_REQUESTS_INVENTORY_URL)
        _require_safe_outbound_url("RESOURCE_SERVICE_URL", self.RESOURCE_SERVICE_URL)
        _require_safe_outbound_url("PAYMENT_SERVICE_URL", self.PAYMENT_SERVICE_URL)

    @property
    def REDIS_PUBSUB_URL_RESOLVED(self) -> str:
        """REDIS_PUBSUB_URL with auth derived from REDIS_URL if not explicitly set.

        Default behaviour: take REDIS_URL (which has auth in prod) and swap
        /0 → /1 so pubsub runs on db 1. If REDIS_PUBSUB_URL is explicitly set
        in env, it wins (escape hatch for separate Redis instance).
        """
        if self.REDIS_PUBSUB_URL:
            return self.REDIS_PUBSUB_URL
        if self.REDIS_URL:
            if self.REDIS_URL.endswith("/0"):
                return self.REDIS_URL[:-2] + "/1"
            return f"{self.REDIS_URL.rstrip('/')}/1"
        return "redis://redis:6379/1"


# Модульный синглтон: сохраняет import-time fail-fast (сервис с битым конфигом
# не поднимается) и прежний интерфейс `from ... import settings`.
settings = Settings()
