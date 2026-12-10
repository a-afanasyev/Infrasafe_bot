"""Тот же telegram_file_id (Telegram отдаёт его на одинаковые байты) в фото работ.

Раньше MEDIA-02 молча возвращал прежнюю строку — «фото до» уходило в
materials_photo этой заявки или в документ прихода, а ядро отвечало
«загружено». Теперь для фото работ: та же заявка и группа → прежняя строка,
иначе duplicate_photo (409). Документы и прочее — по-старому.
"""
import pytest

from access_test_utils import FakeTelegram, make_fake_message


def _svc():
    from app.services.media_storage import MediaStorageService

    svc = MediaStorageService.__new__(MediaStorageService)
    svc.telegram = FakeTelegram()
    return svc


def _persist(svc, message, request_number, category):
    return svc._persist_upload_sync(
        message, request_number=request_number, category=category, description=None, tags=None,
        uploaded_by=1, filename="p.png", content_type="image/png", file_size=10)


@pytest.mark.parametrize("first, second", [
    (("261211-001", "materials_photo"), ("261211-001", "before_photo")),
    (("rc-0123456789ab", "document"), ("261211-001", "before_photo")),
    (("261211-001", "before_photo"), ("261211-002", "before_photo")),
    (("261211-001", "completion_photo"), ("261211-001", "materials_photo")),
])
def test_same_file_into_other_work_photo_group_refused(first, second):
    from app.services.media_storage import DuplicatePhotoError

    svc = _svc()
    message = make_fake_message(file_id=f"TGFILE-{first[1]}-{second[0]}-{second[1]}")
    _persist(svc, message, *first)
    with pytest.raises(DuplicatePhotoError):
        _persist(svc, message, *second)


def test_same_file_same_request_and_group_is_idempotent():
    svc = _svc()
    message = make_fake_message(file_id="TGFILE-idem-before")
    first = _persist(svc, message, "261211-003", "before_photo")
    again = _persist(svc, message, "261211-003", "before_photo")
    assert again.id == first.id


def test_same_file_after_its_row_was_deleted_is_refused():
    from app.db.database import SessionLocal
    from app.models.media import MediaFile
    from app.services.media_storage import DuplicatePhotoError

    svc = _svc()
    message = make_fake_message(file_id="TGFILE-deleted-before")
    first = _persist(svc, message, "261211-005", "before_photo")
    with SessionLocal() as db:
        db.query(MediaFile).filter(MediaFile.id == first.id).update({"status": "deleted"})
        db.commit()
    with pytest.raises(DuplicatePhotoError):
        _persist(svc, message, "261211-005", "before_photo")


def test_documents_still_reuse_existing_row():
    svc = _svc()
    message = make_fake_message(file_id="TGFILE-doc-reuse")
    first = _persist(svc, message, "rc-aaaaaaaaaaaa", "document")
    again = _persist(svc, message, "rc-bbbbbbbbbbbb", "document")
    assert again.id == first.id


def test_enum_category_is_checked_by_value():
    from app.schemas.media import MediaCategoryEnum
    from app.services.media_storage import DuplicatePhotoError

    svc = _svc()
    message = make_fake_message(file_id="TGFILE-enum")
    _persist(svc, message, "261211-004", "materials_photo")
    with pytest.raises(DuplicatePhotoError):
        _persist(svc, message, "261211-004", MediaCategoryEnum.BEFORE_PHOTO)
