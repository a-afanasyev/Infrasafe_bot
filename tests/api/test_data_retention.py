"""A12-09: плановая очистка по срокам. По умолчанию — только подсчёт."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

import uk_management_bot.database.session as session_mod
from uk_management_bot.database.models.notification import Notification
from uk_management_bot.database.models.request import Request
from uk_management_bot.database.models.user import User
from uk_management_bot.services.data_retention import run_retention

pytestmark = pytest.mark.asyncio
NOW = datetime(2032, 1, 1, tzinfo=timezone.utc)
ARGS = dict(notifications_days=365, requests_years=5, now=NOW)


@pytest.fixture(autouse=True)
def _wire(monkeypatch, db_session_factory):
    monkeypatch.setattr(session_mod, "AsyncSessionLocal", db_session_factory)


async def _seed(db):
    u = User(telegram_id=773001, roles='["applicant"]', status="approved")
    db.add(u)
    await db.flush()
    db.add_all([
        Notification(user_id=u.id, notification_type="t", content="old",
                     created_at=NOW - timedelta(days=400)),
        Notification(user_id=u.id, notification_type="t", content="fresh",
                     created_at=NOW - timedelta(days=10)),
        Request(request_number="260101-001", user_id=u.id, category="plumbing", description="x",
                status="Принято", urgency="low", completed_at=NOW - timedelta(days=365 * 6)),
        Request(request_number="300101-001", user_id=u.id, category="plumbing", description="x",
                status="Принято", urgency="low", completed_at=NOW - timedelta(days=30)),
        Request(request_number="260101-002", user_id=u.id, category="plumbing", description="x",
                status="В работе", urgency="low", created_at=NOW - timedelta(days=365 * 6)),
    ])
    await db.commit()


async def _notifications(db):
    return (await db.execute(select(func.count()).select_from(Notification))).scalar()


async def test_dry_run_counts_and_deletes_nothing(db_session):
    await _seed(db_session)
    result = await run_retention(dry_run=True, **ARGS)
    assert result == {"dry_run": True, "notifications_expired": 1, "notifications_deleted": 0,
                      "requests_expired": 1}
    assert await _notifications(db_session) == 2


async def test_apply_deletes_only_expired_notifications(db_session):
    await _seed(db_session)
    result = await run_retention(dry_run=False, **ARGS)
    assert result["notifications_deleted"] == 1
    db_session.expire_all()
    left = (await db_session.execute(select(Notification.content))).scalars().all()
    assert left == ["fresh"]
    # заявки пока только считаются (первые достигнут 5 лет в 2031) — текст на месте
    assert (await db_session.execute(select(func.count()).select_from(Request))).scalar() == 3
