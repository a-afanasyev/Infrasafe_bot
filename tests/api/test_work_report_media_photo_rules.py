"""Публикатор при включённом правиле фото (N6, Р9, Р48; флаг PHOTO_RULES_ENABLED).

«До» — только фото мастера (`before_photo`), фото жителя в публикацию не
попадает; при нескольких фото в группе автоподбор берёт первое, менеджер может
сменить вручную. Флаг выключен — прежнее поведение (`test_work_report_media.py`).
"""
from datetime import datetime, timezone

import pytest

from uk_management_bot.config.settings import settings
from uk_management_bot.database.models.work_report import WorkReport
from uk_management_bot.services.work_report_service import (
    MediaValidationError,
    autofill_media,
    validate_media_ids,
)

NUMBER = "261209-001"


def _photo(id_, **over):
    return {"id": id_, "file_type": "photo", "status": "active", "file_size": 1024, **over}


class FakeMediaClient:
    def __init__(self, by_category: dict[str, list[dict]]):
        self._by_category = by_category
        self.categories: list[str] = []

    async def get_request_media(self, request_number: str, category: str, limit: int = 50):
        self.categories.append(category)
        return self._by_category.get(category, [])


def _report() -> WorkReport:
    return WorkReport(
        id=1, request_number=NUMBER, category_key="plumbing", address_public="test",
        performed_at=datetime.now(timezone.utc), before_media_ids=[], after_media_ids=[],
        media_meta=[], locked_media_ids=[], status="pending", source="auto",
    )


@pytest.fixture(autouse=True)
def rule_on(monkeypatch):
    monkeypatch.setattr(settings, "PHOTO_RULES_ENABLED", True)


@pytest.mark.asyncio
async def test_autofill_takes_first_photo_of_each_group():
    client = FakeMediaClient({
        "before_photo": [_photo(1, status="archived"), _photo(2), _photo(3)],
        "completion_photo": [_photo(10), _photo(11)],
    })
    result = await autofill_media(None, client, _report())
    assert result.before_media_ids == [2]   # первое ПОДХОДЯЩЕЕ, архивное пропущено
    assert result.after_media_ids == [10]


@pytest.mark.asyncio
async def test_autofill_never_falls_back_to_resident_photo():
    client = FakeMediaClient({
        "request_photo": [_photo(1)],
        "completion_photo": [_photo(10)],
    })
    result = await autofill_media(None, client, _report())
    assert result.before_media_ids == []
    assert result.after_media_ids == [10]
    assert result.status == "pending"       # обязателен только результат
    assert "request_photo" not in client.categories


@pytest.mark.asyncio
async def test_manager_can_pick_another_master_photo():
    client = FakeMediaClient({
        "before_photo": [_photo(2), _photo(3)],
        "completion_photo": [_photo(10), _photo(11)],
    })
    await validate_media_ids(client, NUMBER, [3], [11])


@pytest.mark.asyncio
async def test_manager_cannot_pick_resident_photo():
    client = FakeMediaClient({
        "request_photo": [_photo(1)],
        "before_photo": [_photo(2)],
        "completion_photo": [_photo(10)],
    })
    with pytest.raises(MediaValidationError, match="does not belong"):
        await validate_media_ids(client, NUMBER, [1], [10])
