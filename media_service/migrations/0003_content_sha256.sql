-- 0003_content_sha256.sql
--
-- Контроль повторов фото работ (материалы v2, этап 0, N12): SHA-256 загруженных
-- байтов. Один и тот же файл — одна живая запись: повтор в ту же заявку и группу
-- возвращает прежнюю запись, в другую — отказ `duplicate_photo`.
--
-- Хэш пишется только новым фото работ и только при включённой проверке
-- (PHOTO_DEDUP_ENABLED); существующие строки остаются NULL и в индекс не входят,
-- поэтому индекс создаётся на любой рабочей БД без конфликтов.
--
-- Идемпотентно — безопасно перезапускать (шаг media-migrate на каждом деплое).
-- Модель app/models/media.py:MediaFile — держать в синхроне (дрейф-гейт).

ALTER TABLE media_files ADD COLUMN IF NOT EXISTS content_sha256 VARCHAR(64);
CREATE UNIQUE INDEX IF NOT EXISTS uq_media_files_content_sha256_live
    ON media_files (content_sha256)
    WHERE content_sha256 IS NOT NULL AND status NOT IN ('archived', 'deleted');
