"""
Конфигурация MediaService
"""

from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field
from typing import List


class Settings(BaseSettings):
    """Настройки приложения"""

    # === APPLICATION ===
    # AUD6-P2-46: app_name/app_version/api_host/api_port/api_prefix удалены —
    # значения в коде захардкожены (uvicorn поднимается из Dockerfile, префикс
    # прошит в роутерах), поля были фантомными ручками с нулём читателей.
    debug: bool = False

    # === DATABASE ===
    # ARCH-106 Phase 2 (AC «no hardcoded defaults for secrets»): дефолта нет — URI
    # содержит пароль. На проде приходит из Doppler как MEDIA_DATABASE_URL (см.
    # docker-compose.media.yml / docker-compose.profk.yml), локально — из .env.
    database_url: str
    database_echo: bool = False

    # === TELEGRAM ===
    telegram_bot_token: str

    # === CHANNELS ===
    # SEC-065: channel IDs are deployment config, not source constants. Default
    # to empty and require env in production (fail-fast below). Dev/test
    # (debug=True) tolerates empty.
    channel_requests: str = Field(default="", validation_alias="CHANNEL_REQUESTS")
    channel_reports: str = Field(default="", validation_alias="CHANNEL_REPORTS")
    channel_archive: str = Field(default="", validation_alias="CHANNEL_ARCHIVE")
    channel_backup: str = Field(default="", validation_alias="CHANNEL_BACKUP")
    # CHANNEL_ACCESS — отдельный канал домена контроля доступа (ANPR/шлагбаум).
    # ОПЦИОНАЛЬНЫЙ: НЕ входит в SEC-065 fail-fast, чтобы не ломать существующие
    # прод-деплои, у которых его ещё нет. Наличие валидируется ЛЕНИВО — только
    # при access-загрузке (см. MediaStorageService.upload_domain_media →
    # ChannelNotConfiguredError → HTTP 503).
    channel_access: str = Field(default="", validation_alias="CHANNEL_ACCESS")

    # === SECURITY ===
    # SEC-066: empty default + fail-fast (below) when empty/dev-string in prod.
    secret_key: str = Field(default="", validation_alias="SECRET_KEY")
    api_keys: str = Field(default="", validation_alias="MEDIA_API_KEYS")
    allowed_origins: str = Field(default="", description="Comma-separated allowed origins. Required in production.")

    @property
    def api_keys_list(self) -> List[str]:
        """Parse comma-separated API keys string into list."""
        if not self.api_keys or not self.api_keys.strip():
            return []
        return [k.strip() for k in self.api_keys.split(",") if k.strip()]

    # === FILE LIMITS ===
    max_file_size: int = 50 * 1024 * 1024  # 50MB
    allowed_file_types: List[str] = ["image/jpeg", "image/png", "image/gif", "video/mp4", "video/mov"]

    # Контроль повторов фото работ (N12, материалы v2 этап 0): тот же файл в
    # другой заявке или группе → 409 duplicate_photo. Выключено — поведение
    # прежнее, хэш не считается. Включать вместе с PHOTO_RULES_ENABLED у UK.
    photo_dedup_enabled: bool = False

    # AUD6-P2-46: удалены фантомные секции REDIS (redis в сервисе не
    # используется вовсе), MONITORING (log_level задан и в env, но не читался
    # никем) и FEATURES (три флага без единой строчки реализации) — 11 полей,
    # ноль читателей по git grep.

    # === PREVIEW CACHE / TELEGRAM CONCURRENCY ===
    # Публичная витрина «до/после» запрашивает десятки изображений за одну
    # загрузку страницы. Каждый промах кэша — это скачивание из Telegram
    # (~1 с), поэтому: (а) отдаём превью, а не оригинал, (б) кладём превью на
    # диск, (в) ограничиваем число одновременных скачиваний.
    preview_cache_dir: str = "/app/.preview-cache"
    # Лимит в ЗАЯВКАХ, а не в файлах: кэш разложен по каталогу на заявку, и
    # вытесняется целая заявка (все её превью) — так лимит совпадает с тем, как
    # на витрину смотрят: последние N выполненных работ.
    # Уборка кладёт каталог на подъезд-день (`cl-<id задания>`): при сотне каталогов
    # прогретые утром превью вытеснялись бы к вечеру вместе с превью витрины.
    preview_cache_max_requests: int = 500
    preview_max_px: int = 480
    preview_jpeg_quality: int = 72
    # A10-SAT-01: потолок пикселей ИСХОДНИКА для превью. Лимит 50 МБ входа
    # пиксели не ограничивает (однотонный PNG 13000×13000 < 1 МБ, а в RGB —
    # 0,5 ГБ); дефолт Pillow ругается только с 89 Мпкс. 40 Мпкс покрывает любой
    # телефон (12–50 Мпкс JPEG декодируется draft'ом до thumbnail).
    preview_max_source_pixels: int = 40_000_000
    # Больше 4 одновременных скачиваний Telegram всё равно не отдаёт быстрее, а
    # очередь из них выедает пул соединений и воркеры.
    telegram_download_concurrency: int = 4

    # BUG-189 (2026-09-09): edge-nginx отдаёт браузеру 504 через 30 с. Раньше
    # и aiogram-сессия (get_file), и httpx-скачивание ждали по 60 с — одно
    # повисшее соединение с Telegram гарантированно превращалось в сломанную
    # картинку, хотя ретрай через полсекунды успевал за секунду. Худший случай
    # трёх попыток download_file с backoff обязан укладываться в бюджет edge:
    # 3 × connect + 0.5 + 1.5 с — см. test_download_retry.py.
    telegram_api_timeout_seconds: float = 15.0
    # Одна попытка send_photo (их две, см. telegram_client.SEND_PHOTO_BACKOFF_SECONDS).
    telegram_send_photo_attempt_timeout_seconds: float = 8.0
    telegram_download_connect_timeout_seconds: float = 5.0
    telegram_download_read_timeout_seconds: float = 20.0
    # AUD7-ARCH-03 (остаток BUG-189): connect-таймауты уложены в бюджет, но
    # общий цикл — нет: каждая из трёх попыток заново звала get_file (до 15 с)
    # и читала файл (до 20 с), плюс ожидание семафора — по коду допустимы
    # 47–62 с. Один общий deadline на очередь + get_file + чтение + ретраи,
    # строго меньше 30 с edge: поздняя попытка не стартует, повисшее чтение
    # обрывается, потребитель получает ошибку, а не 504 от nginx.
    telegram_download_total_budget_seconds: float = 25.0

    # extra="ignore" обязателен с удалением полей (AUD6-P2-46): на прод-хостах
    # media_service/.env всё ещё содержит LOG_LEVEL и прочие снятые ключи —
    # без ignore pydantic-settings роняет старт на extra_forbidden.
    model_config = SettingsConfigDict(env_file=".env", case_sensitive=False, extra="ignore")


# Глобальный экземпляр настроек
settings = Settings()

# SEC-066 fail-fast: reject empty or insecure-default secret_key in production.
if not settings.debug and (
    not settings.secret_key or settings.secret_key.startswith("dev_secret_key_")
):
    raise RuntimeError(
        "SECRET_KEY must be set via environment variable in production. "
        "Generate with: openssl rand -hex 32"
    )

# SEC-065 fail-fast: Telegram channel IDs must come from env in production —
# they are no longer hardcoded. Required env vars: CHANNEL_REQUESTS,
# CHANNEL_REPORTS, CHANNEL_ARCHIVE, CHANNEL_BACKUP.
if not settings.debug:
    _missing_channels = [
        name
        for name in ("channel_requests", "channel_reports", "channel_archive", "channel_backup")
        if not getattr(settings, name)
    ]
    if _missing_channels:
        raise RuntimeError(
            "Telegram channel IDs must be set via env in production "
            f"(missing: {', '.join(_missing_channels)}). Set CHANNEL_REQUESTS, "
            "CHANNEL_REPORTS, CHANNEL_ARCHIVE, CHANNEL_BACKUP."
        )

# SEC-022 fail-fast: wildcard CORS (`ALLOWED_ORIGINS=*`) must never reach
# production. In prod (debug=False) reject "*" — whether it is the whole value
# or one item of the comma-separated list (e.g. `https://x.com,*`). Dev
# (debug=True) still tolerates "*", as before.
if not settings.debug:
    _origins = [o.strip() for o in settings.allowed_origins.split(",") if o.strip()]
    if "*" in _origins:
        raise RuntimeError(
            "ALLOWED_ORIGINS must not contain '*' in production (DEBUG=False). "
            "Set an explicit origin list, e.g. ALLOWED_ORIGINS=https://infrasafe.uz."
        )


class TelegramChannels:
    """Конфигурация Telegram каналов"""

    REQUESTS = "requests"
    REPORTS = "reports"
    ARCHIVE = "archive"
    BACKUP = "backup"
    ACCESS = "access"

    CHANNEL_MAPPING = {
        REQUESTS: settings.channel_requests,
        REPORTS: settings.channel_reports,
        ARCHIVE: settings.channel_archive,
        BACKUP: settings.channel_backup,
        ACCESS: settings.channel_access
    }

    @classmethod
    def get_channel_username(cls, purpose: str) -> str:
        """Получить username канала по назначению"""
        return cls.CHANNEL_MAPPING.get(purpose, cls.CHANNEL_MAPPING[cls.REQUESTS])


class FileCategories:
    """Категории файлов"""

    # Заявки
    REQUEST_PHOTO = "request_photo"
    REQUEST_VIDEO = "request_video"
    REQUEST_DOCUMENT = "request_document"

    # Отчеты
    REPORT_PHOTO = "report_photo"
    REPORT_VIDEO = "report_video"
    COMPLETION_PHOTO = "completion_photo"
    COMPLETION_VIDEO = "completion_video"
    # Фото исполнителя «до работ» — тот же канал отчётов, что «после»
    BEFORE_PHOTO = "before_photo"
    # Фото материалов/обрезков (UK «Материалы v2»: /requests/{n}/materials/waste)
    MATERIALS_PHOTO = "materials_photo"
    # Фото уборки подъезда — канал отчётов; в белый список UK-прокси НЕ входит:
    # грузит только сервер UK своим протоколом (services/cleaning/uploads.py)
    CLEANING_PHOTO = "cleaning_photo"
    # Фото разделов паспорта дома — канал отчётов; грузит только сервер UK
    # (services/building_passport/photos.py), «номер заявки» — `bp` + 18 hex ключа операции
    PASSPORT_PHOTO = "passport_photo"

    # Обратная связь (жалобы/пожелания)
    FEEDBACK_PHOTO = "feedback_photo"

    # Контроль доступа (ANPR/шлагбаум): различаем номер vs обзор внутри
    # одного канала «access» через category.
    ACCESS_PLATE = "access_plate"
    ACCESS_OVERVIEW = "access_overview"

    # Документы жителей (верификация): бот шифрует скан до отправки — сюда
    # приходит непрозрачный blob, узкий endpoint /upload-resident-document.
    RESIDENT_DOCUMENT = "resident_document"

    # Системные
    ARCHIVE = "archive"
    BACKUP = "backup"

    # Маппинг категорий к каналам
    CATEGORY_TO_CHANNEL = {
        REQUEST_PHOTO: TelegramChannels.REQUESTS,
        REQUEST_VIDEO: TelegramChannels.REQUESTS,
        REQUEST_DOCUMENT: TelegramChannels.REQUESTS,
        REPORT_PHOTO: TelegramChannels.REPORTS,
        REPORT_VIDEO: TelegramChannels.REPORTS,
        COMPLETION_PHOTO: TelegramChannels.REPORTS,
        COMPLETION_VIDEO: TelegramChannels.REPORTS,
        BEFORE_PHOTO: TelegramChannels.REPORTS,
        MATERIALS_PHOTO: TelegramChannels.REPORTS,
        CLEANING_PHOTO: TelegramChannels.REPORTS,
        PASSPORT_PHOTO: TelegramChannels.REPORTS,
        FEEDBACK_PHOTO: TelegramChannels.REQUESTS,
        ACCESS_PLATE: TelegramChannels.ACCESS,
        ACCESS_OVERVIEW: TelegramChannels.ACCESS,
        RESIDENT_DOCUMENT: TelegramChannels.ARCHIVE,
        ARCHIVE: TelegramChannels.ARCHIVE,
        BACKUP: TelegramChannels.BACKUP
    }

    @classmethod
    def get_channel_for_category(cls, category: str) -> str:
        """Получить канал для категории файла"""
        return cls.CATEGORY_TO_CHANNEL.get(category, TelegramChannels.REQUESTS)


class ErrorMessages:
    """Сообщения об ошибках"""

    FILE_TOO_LARGE = "Файл слишком большой"
    FILE_TYPE_NOT_ALLOWED = "Тип файла не поддерживается"
    CHANNEL_NOT_FOUND = "Канал не найден"
    ACCESS_CHANNEL_NOT_CONFIGURED = (
        "access channel not configured: set CHANNEL_ACCESS env"
    )
    UPLOAD_FAILED = "Ошибка загрузки"
    FILE_NOT_FOUND = "Файл не найден"
    INVALID_API_KEY = "Неверный API ключ"
    ACCESS_DENIED = "Доступ запрещен"