"""
Модели данных для MediaService
Основано на спецификации docs/Archive/2026-09-23-root-reports/photo.md (архив)
"""

from sqlalchemy import Column, Integer, String, Text, Boolean, DateTime, BigInteger, JSON, Index, text
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.sql import func
from typing import List

Base = declarative_base()

# «Живая» запись для контроля повторов: всё, кроме архива и удалённого.
# archiving/deleting входят — переход может откатиться обратно в active.
_LIVE_HASH_PREDICATE = "content_sha256 IS NOT NULL AND status NOT IN ('archived', 'deleted')"


class MediaFile(Base):
    """Метаданные медиа-файлов в Telegram каналах"""

    __tablename__ = "media_files"
    # Partial-индекс из migrations/0001_publication_lock.sql — объявлен и в модели,
    # чтобы fresh-БД (create_all) и мигрированная совпадали (A9-P2-21, дрейф-гейт).
    __table_args__ = (
        Index(
            "ix_media_files_publication_locked",
            "publication_locked",
            postgresql_where=text("publication_locked"),
        ),
        # Контроль повторов фото работ (migrations/0003_content_sha256.sql): один
        # и тот же файл — одна живая запись. Хэш пишется только фото работ и
        # только при включённой проверке, остальные строки — NULL и вне индекса.
        Index(
            "uq_media_files_content_sha256_live",
            "content_sha256",
            unique=True,
            postgresql_where=text(_LIVE_HASH_PREDICATE),
            sqlite_where=text(_LIVE_HASH_PREDICATE),
        ),
    )

    id = Column(Integer, primary_key=True, index=True)

    # === TELEGRAM IDENTIFIERS ===
    telegram_channel_id = Column(BigInteger, nullable=False, index=True)  # ID канала
    telegram_message_id = Column(Integer, nullable=False, index=True)     # ID сообщения
    telegram_file_id = Column(String(200), nullable=False, unique=True)  # Уникальный file_id
    telegram_file_unique_id = Column(String(200), nullable=True)         # Unique file_id

    # === FILE METADATA ===
    file_type = Column(String(20), nullable=False)  # photo, video, document
    original_filename = Column(String(255), nullable=True)
    file_size = Column(Integer, nullable=True)       # Размер в байтах
    mime_type = Column(String(100), nullable=True)   # image/jpeg, video/mp4
    # SHA-256 загруженных байтов (hex) — контроль повторов фото работ (N12).
    content_sha256 = Column(String(64), nullable=True)
    # dHash 64 бита (migrations/0004) — похожие фото в разных заявках, только сигнал (5.2).
    content_phash = Column(BigInteger, nullable=True)

    # === CONTENT METADATA ===
    title = Column(String(255), nullable=True)       # Заголовок файла
    description = Column(Text, nullable=True)        # Описание
    caption = Column(Text, nullable=True)            # Caption в Telegram

    # === ASSOCIATIONS ===
    request_number = Column(String(20), nullable=True, index=True)  # Связь с заявкой
    uploaded_by_user_id = Column(Integer, nullable=False)
    # Telegram ID загрузившего — рядом с внутренним users.id (решение владельца
    # 2026-09-29). BIGINT: Telegram ID не влезает в INT4. Существующие БД —
    # migrations/0002_uploaded_by_telegram_id.sql (create_all колонку не добавит).
    uploaded_by_telegram_id = Column(BigInteger, nullable=True, index=True)

    # === CATEGORIZATION ===
    category = Column(String(50), nullable=False)    # request_photo, report_photo, etc.
    subcategory = Column(String(100), nullable=True) # before_work, after_work, damage, etc.

    # === TAGGING SYSTEM ===
    tags = Column(JSON, nullable=True)              # ["urgent", "electrical", "building_A"]
    auto_tags = Column(JSON, nullable=True)         # Автоматически сгенерированные теги

    # === STATUS ===
    status = Column(String(20), default="active")   # active, archived, deleted, archiving, deleting
    is_public = Column(Boolean, default=False)      # Можно ли показывать другим пользователям

    # === PUBLICATION LOCK ===
    # Зарезервирован для публичного показа (см. migrations/0001_publication_lock.sql
    # для патча существующих БД — create_all этот столбец на них не добавит).
    publication_locked = Column(Boolean, nullable=False, default=False, server_default="false")

    # === TECHNICAL ===
    upload_source = Column(String(50), nullable=True)  # telegram, web, mobile
    processing_status = Column(String(20), default="ready")  # ready, processing, failed
    thumbnail_file_id = Column(String(200), nullable=True)   # ID превью (для видео)

    # === TIMESTAMPS ===
    uploaded_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())
    archived_at = Column(DateTime(timezone=True), nullable=True)

    def __repr__(self):
        return f"<MediaFile(id={self.id}, type='{self.file_type}', category='{self.category}')>"

    @property
    def is_active(self) -> bool:
        """Проверяет, активен ли медиа-файл"""
        return self.status == "active"

    @property
    def is_image(self) -> bool:
        """Проверяет, является ли файл изображением"""
        return self.file_type == "photo" or (self.mime_type and self.mime_type.startswith("image/"))

    @property
    def is_video(self) -> bool:
        """Проверяет, является ли файл видео"""
        return self.file_type == "video" or (self.mime_type and self.mime_type.startswith("video/"))

    @property
    def tag_list(self) -> List[str]:
        """Возвращает список тегов"""
        return self.tags or []

    def add_tag(self, tag: str) -> None:
        """Добавляет тег к файлу"""
        if not self.tags:
            self.tags = []
        if tag not in self.tags:
            self.tags.append(tag)

    def remove_tag(self, tag: str) -> None:
        """Удаляет тег из файла"""
        if self.tags and tag in self.tags:
            self.tags.remove(tag)

    def has_tag(self, tag: str) -> bool:
        """Проверяет наличие тега"""
        return tag in (self.tags or [])


class MediaTag(Base):
    """Система тегирования медиа-файлов"""

    __tablename__ = "media_tags"

    id = Column(Integer, primary_key=True)
    tag_name = Column(String(50), nullable=False, unique=True, index=True)
    tag_category = Column(String(30), nullable=True)  # location, type, priority, etc.
    description = Column(String(255), nullable=True)
    color = Column(String(7), nullable=True)          # HEX цвет для UI
    is_system = Column(Boolean, default=False)        # Системный тег
    usage_count = Column(Integer, default=0)          # Количество использований
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    def __repr__(self):
        return f"<MediaTag(name='{self.tag_name}', category='{self.tag_category}')>"

    def increment_usage(self):
        """Увеличивает счетчик использования"""
        self.usage_count += 1


class MediaChannel(Base):
    """Конфигурация каналов для хранения медиа"""

    __tablename__ = "media_channels"

    id = Column(Integer, primary_key=True)

    # === CHANNEL INFO ===
    channel_name = Column(String(100), nullable=False, unique=True)  # uk_media_requests
    channel_id = Column(BigInteger, nullable=True)     # Telegram channel ID (заполняется при первом использовании)
    channel_username = Column(String(100), nullable=True)           # @uk_media_requests_private

    # === PURPOSE ===
    purpose = Column(String(50), nullable=False)     # requests, reports, archive, backup
    category = Column(String(30), nullable=True)     # photo, video, documents
    max_file_size = Column(Integer, default=50*1024*1024)  # 50MB default

    # === ACCESS CONTROL ===
    is_active = Column(Boolean, default=True)
    is_backup_channel = Column(Boolean, default=False)
    access_level = Column(String(20), default="private")  # private, public, restricted

    # === CONFIGURATION ===
    auto_caption_template = Column(Text, nullable=True)    # Шаблон для подписей
    retention_days = Column(Integer, nullable=True)        # Время хранения (дни)
    compression_enabled = Column(Boolean, default=False)   # Сжатие файлов

    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    def __repr__(self):
        return f"<MediaChannel(name='{self.channel_name}', purpose='{self.purpose}')>"

    @property
    def is_available(self) -> bool:
        """Проверяет, доступен ли канал"""
        return self.is_active

    def get_max_file_size_mb(self) -> float:
        """Возвращает максимальный размер файла в MB"""
        return self.max_file_size / (1024 * 1024)

