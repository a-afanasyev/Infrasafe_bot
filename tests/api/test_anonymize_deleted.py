"""Разовый проход A13-06: подсчёт ничего не меняет, --apply обезличивает только удалённых."""
from datetime import datetime, timezone
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from uk_management_bot.database.models.user import User
from uk_management_bot.dbops import anonymize_deleted as job

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _wire(monkeypatch, db_session_factory):
    monkeypatch.setattr(job, "AsyncSessionLocal", db_session_factory)
    monkeypatch.setattr(job.anonymization, "cleanup_after_commit", AsyncMock())


async def _seed(db):
    now = datetime(2026, 11, 1, tzinfo=timezone.utc)
    db.add_all([
        User(telegram_id=772001, first_name="Удалён", phone="+998900000001", roles='["applicant"]',
             status="deleted", deleted_at=now),
        User(telegram_id=772002, first_name="Живой", phone="+998900000002", roles='["applicant"]',
             status="approved"),
    ])
    await db.commit()


async def test_count_only_changes_nothing(db_session):
    await _seed(db_session)
    assert await job.run(apply=False) == 0
    rows = (await db_session.execute(select(User).order_by(User.telegram_id))).scalars().all()
    assert [u.telegram_id for u in rows] == [772001, 772002]


async def test_apply_anonymizes_only_deleted(db_session):
    await _seed(db_session)
    assert await job.run(apply=True) == 0
    db_session.expire_all()
    deleted, alive = (await db_session.execute(select(User).order_by(User.id))).scalars().all()
    assert deleted.telegram_id < 0 and deleted.phone is None
    assert alive.telegram_id == 772002 and alive.phone == "+998900000002"
    assert await job.candidate_ids() == []  # повторный запуск — нечего делать
