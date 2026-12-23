"""Обезличивание пользователя (A12-03 / A13-06, решение владельца 2026-12-08).

Профиль обезличивается, заявки остаются за тем же пользователем (автор — метка),
журнал остаётся без ПДн, тот же человек может зарегистрироваться заново.
"""
import json
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

from uk_management_bot.database.models.audit import AuditLog
from uk_management_bot.database.models.notification import Notification
from uk_management_bot.database.models.refresh_token import RefreshToken
from uk_management_bot.database.models.request import Request
from uk_management_bot.database.models.user import User
from uk_management_bot.database.models.user_verification import DocumentType, UserDocument
from uk_management_bot.services import anonymization as anon

pytestmark = pytest.mark.asyncio
NOW = datetime(2026, 12, 9, tzinfo=timezone.utc)


async def _resident(db, tg=771001, roles='["applicant"]'):
    u = User(telegram_id=tg, username="ivan_tg", first_name="Иван", last_name="Петров",
             phone="+998901112233", email=f"{tg}@example.invalid", roles=roles,
             active_role="applicant", status="approved", verification_status="pending",
             passport_series="AA", passport_number="1234567", verification_notes="звонил, Иван П.",
             pd_consent_at=NOW, pd_consent_version="1")
    db.add(u)
    await db.flush()
    db.add(UserDocument(user_id=u.id, document_type=DocumentType.PASSPORT, media_id=tg,
                        encryption_key=b"k" * 32,
                        document_uuid=f"00000000-0000-4000-8000-{tg:012d}"))
    db.add(RefreshToken(user_id=u.id, token_hash=f"h{tg}", family_id="f" * 36,
                        expires_at=NOW + timedelta(days=30)))
    db.add(Request(request_number="261209-001", user_id=u.id, category="plumbing",
                   description="течёт кран", status="Выполнена", urgency="low"))
    await db.flush()
    db.add(Notification(user_id=u.id, notification_type="status", content="Иван, заявка готова"))
    db.add(AuditLog(user_id=u.id, telegram_user_id=tg, action="user.registered",
                    details={"first_name": "Иван", "phone": "+998901112233", "apartment_id": 5}))
    db.add(AuditLog(user_id=None, action="resident.approved",
                    details={"target_user_id": u.id, "name": "Иван Петров"}))
    # Посторонняя строка: то же число в details, но про другое — не трогаем.
    db.add(AuditLog(user_id=None, action="request.created",
                    details={"apartment_id": u.id, "name": "Кран"}))
    await db.commit()
    await db.refresh(u)
    return u


async def _count(db, model, user_id):
    return (await db.execute(
        select(func.count()).select_from(model).where(model.user_id == user_id))).scalar()


async def test_resident_is_anonymized_and_requests_stay(db_session):
    u = await _resident(db_session)
    uid = u.id

    res = await anon.anonymize_user(db_session, u, confirmed_by_id=None)
    await db_session.commit()

    assert res.old_telegram_id == 771001 and res.purge.media_ids == (771001,)
    await db_session.refresh(u)
    assert u.telegram_id == -uid
    assert u.first_name == anon.RESIDENT_LABEL
    for field in ("username", "last_name", "phone", "email", "passport_series",
                  "passport_number", "verification_notes"):
        assert getattr(u, field) is None, field
    assert u.status == "deleted" and u.deleted_at is not None
    assert u.pd_consent_at is not None and u.pd_consent_version == "1"  # доказательство согласия
    assert anon.is_anonymized(u)

    for model in (UserDocument, RefreshToken, Notification):
        assert await _count(db_session, model, uid) == 0, model.__name__
    req = (await db_session.execute(select(Request))).scalar_one()
    assert req.user_id == uid and req.description == "течёт кран"  # текст — до плановой очистки


async def test_audit_rows_stay_without_pii(db_session):
    u = await _resident(db_session)
    uid = u.id

    res = await anon.anonymize_user(db_session, u, confirmed_by_id=None)
    await db_session.commit()

    rows = {r.action: r for r in (await db_session.execute(select(AuditLog))).scalars()}
    reg = rows["user.registered"]
    assert reg.telegram_user_id is None and reg.details == {"apartment_id": 5}
    assert rows["resident.approved"].details == {"target_user_id": uid}
    assert rows["request.created"].details == {"apartment_id": uid, "name": "Кран"}  # не наша
    assert rows[anon.AUDIT_ACTION].details == {"subject_user_id": uid}
    assert res.audit_rows_scrubbed == 2
    dump = str([r.details for r in rows.values()])
    assert "Иван" not in dump.replace("Кран", "") and "+998" not in dump


async def test_staff_gets_staff_label(db_session):
    u = await _resident(db_session, tg=771002, roles='["applicant", "executor"]')
    await anon.anonymize_user(db_session, u, confirmed_by_id=None)
    assert u.first_name == anon.STAFF_LABEL


async def test_repeat_is_refused(db_session):
    u = await _resident(db_session)
    await anon.anonymize_user(db_session, u, confirmed_by_id=None)
    await db_session.commit()
    with pytest.raises(anon.AnonymizationRefused):
        await anon.anonymize_user(db_session, u, confirmed_by_id=None)


async def test_same_person_can_register_again(db_session):
    u = await _resident(db_session)
    await anon.anonymize_user(db_session, u, confirmed_by_id=None)
    await db_session.commit()

    again = User(telegram_id=771001, first_name="Иван", roles='["applicant"]',
                 status="pending", verification_status="pending")
    db_session.add(again)
    await db_session.commit()  # UNIQUE(telegram_id) не мешает — у старого он отрицательный
    assert again.id != u.id


async def test_rename_audit_is_scrubbed(db_session):
    """A15-08: переименование пишет details строкой JSON — ФИО оставались в журнале."""
    from uk_management_bot.services.users.rename import AUDIT_ACTION, apply_rename, plan_rename

    u = await _resident(db_session)
    u_id = u.id
    apply_rename(db_session, u, plan_rename(u, "Сидоров Пётр"), actor_id=None)
    db_session.add(AuditLog(user_id=u_id, action="nested",
                            details={"changes": [{"phone": "+998901112233", "field": "x"}]}))
    await db_session.commit()

    await anon.anonymize_user(db_session, u, confirmed_by_id=None)
    await db_session.commit()

    rows = {r.action: r for r in (await db_session.execute(select(AuditLog))).scalars()}
    assert rows[AUDIT_ACTION].telegram_user_id is None
    assert json.loads(rows[AUDIT_ACTION].details) == {"target_user_id": u_id}
    assert rows["nested"].details == {"changes": [{"field": "x"}]}


async def test_rescrub_cleans_rows_of_already_anonymized(db_session):
    u = await _resident(db_session)
    await anon.anonymize_user(db_session, u, confirmed_by_id=None)
    db_session.add(AuditLog(user_id=None, action="old.rename", details=json.dumps(
        {"target_user_id": u.id, "old_full_name": "Иван Петров", "new_full_name": "Пётр"},
        ensure_ascii=False)))
    await db_session.commit()
    assert await anon.rescrub_audit(db_session, u.id) == 1
    assert await anon.rescrub_audit(db_session, u.id) == 0
