"""Похожие фото работ в разных заявках (материалы v2, 5.2, И7) — только сигнал менеджеру.

Точный повтор файла отсекает SHA-256 при загрузке (N12). Пересжатую или обрезанную
копию он не видит — для неё dHash (64 бита по 9×8 серым пикселям), пишется после
сохранения фото под тем же флагом PHOTO_DEDUP_ENABLED. Отказа при загрузке нет:
«до» и «после» одного места похожи, ложные отказы не дали бы закрыть заявку.

Поиск пар: 4 полосы по 16 бит — при расстоянии ≤ 3 хоть одна полоса совпадёт
(принцип Дирихле), сравниваем только внутри корзин.
"""
from __future__ import annotations

import io
import logging
from collections import defaultdict
from datetime import datetime, timezone
from typing import Optional

from PIL import Image, ImageOps
from sqlalchemy import update

from app.core.config import FileCategories, settings
from app.db.database import get_db_context
from app.models.media import MediaFile
from app.services.preview_cache import PREVIEW_FORMATS

logger = logging.getLogger(__name__)

CATEGORIES = frozenset({FileCategories.BEFORE_PHOTO, FileCategories.COMPLETION_PHOTO, FileCategories.MATERIALS_PHOTO})
MAX_DISTANCE = 3  # ponytail: полосы гарантируют поиск только до 3 бит; шире — больше полос/BK-дерево
MAX_ROWS = 20000
MAX_BUCKET = 200  # однотонные кадры (тёмный снимок) сваливаются в одну корзину — не сигнал
MAX_PAIRS = 200
MAX_PIXELS = 16_000_000  # PNG/GIF декодируются целиком (draft ускоряет только JPEG) — ответ загрузки ждёт хэш
MIN_BITS = 8  # почти однотонный кадр: хэш из пары бит — шум
_SIGN = 1 << 63


def phash(category: str, content_type: str, data: bytes) -> Optional[int]:
    """dHash фото работ как BIGINT со знаком; None — не фото работ, не читается или однотонное."""
    if not settings.photo_dedup_enabled or category not in CATEGORIES or not content_type.startswith("image/"):
        return None
    try:
        with Image.open(io.BytesIO(data), formats=PREVIEW_FORMATS) as img:  # те же декодеры, что у превью
            width, height = img.size
            if width * height > min(MAX_PIXELS, settings.preview_max_source_pixels):  # бомба (A10-SAT-01)
                return None
            img.draft("L", (64, 64))
            pixels = ImageOps.exif_transpose(img).convert("L").resize((9, 8), Image.LANCZOS).tobytes()
    except Exception:  # noqa: BLE001 — не изображение / битый файл: сигнала нет
        return None
    bits = 0
    for row in range(8):
        for col in range(8):
            bits = (bits << 1) | (pixels[row * 9 + col] > pixels[row * 9 + col + 1])
    if bits.bit_count() < MIN_BITS or (~bits & ((1 << 64) - 1)).bit_count() < MIN_BITS:
        return None
    return bits - (1 << 64) if bits >= _SIGN else bits


def remember(media_id: int, category: str, content_type: str, data: bytes) -> None:
    """Записать хэш сохранённому фото (рабочий поток, своя короткая сессия)."""
    value = phash(category, content_type, data)
    if value is None:
        return
    with get_db_context() as db:
        db.execute(update(MediaFile).where(MediaFile.id == media_id, MediaFile.content_phash.is_(None))
                   .values(content_phash=value))


def similar_pairs(date_from: datetime, date_to: datetime) -> dict:
    """Пары живых фото работ из РАЗНЫХ заявок с расстоянием ≤ MAX_DISTANCE; хоть одно загружено в окне."""
    with get_db_context() as db:
        rows = db.query(MediaFile.id, MediaFile.request_number, MediaFile.category, MediaFile.uploaded_at,
                        MediaFile.content_phash).filter(
            MediaFile.content_phash.isnot(None), MediaFile.request_number.isnot(None),
            MediaFile.status == "active", MediaFile.uploaded_at < date_to,
        ).order_by(MediaFile.uploaded_at.desc()).limit(MAX_ROWS).all()
    buckets: dict[tuple[int, int], list] = defaultdict(list)
    for row in rows:
        unsigned = row.content_phash % (1 << 64)
        for band in range(4):
            buckets[(band, (unsigned >> (16 * band)) & 0xFFFF)].append((row, unsigned))
    seen: set[tuple[int, int]] = set()
    pairs = []
    skipped = False
    for items in buckets.values():
        if len(items) > MAX_BUCKET:
            skipped = True
            continue
        for i, (a, ha) in enumerate(items):
            for b, hb in items[i + 1:]:
                key = (min(a.id, b.id), max(a.id, b.id))
                if a.request_number == b.request_number or key in seen:
                    continue
                if max(_aware(a.uploaded_at), _aware(b.uploaded_at)) < _aware(date_from):
                    continue
                distance = (ha ^ hb).bit_count()
                if distance <= MAX_DISTANCE:
                    seen.add(key)
                    pairs.append({"distance": distance, "a": _side(a), "b": _side(b)})
    pairs.sort(key=lambda p: (p["distance"], -p["b"]["id"]))
    return {"enabled": settings.photo_dedup_enabled, "pairs": pairs[:MAX_PAIRS],
            "truncated": skipped or len(pairs) > MAX_PAIRS or len(rows) == MAX_ROWS}


def _aware(value: Optional[datetime]) -> datetime:
    """sqlite отдаёт время без зоны — в БД оно UTC."""
    if value is None:
        return datetime.min.replace(tzinfo=timezone.utc)
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _side(row) -> dict:
    return {"id": row.id, "request_number": row.request_number, "category": row.category,
            "uploaded_at": row.uploaded_at.isoformat() if row.uploaded_at else None}
