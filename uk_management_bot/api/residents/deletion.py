"""«Жители» → запросы на удаление данных (A12-03, решение владельца 2026-12-08).

Монтируется в api/main.py ПЕРЕД агрегатором «Жителей» под
/api/v2/residents/deletion-requests: иначе GET /{resident_id} агрегатора
перехватил бы путь с 422. Префикс /api/v2/residents уже заявлен в edge.

Подтверждение необратимо обезличивает профиль (`services/anonymization`) —
отдельное действие каталога `residents.anonymize`. Уведомление жителю — после
commit, в фоне, по прежнему Telegram ID (у профиля он уже заменён).
"""
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from uk_management_bot.api import telegram_send
from uk_management_bot.api.dependencies import get_db, require_action
from uk_management_bot.api.rate_limit import limiter
from uk_management_bot.database.models.user import User
from uk_management_bot.services import anonymization
from uk_management_bot.services.residents import deletion_requests as svc
from uk_management_bot.utils.helpers import get_text
from uk_management_bot.utils.user_names import full_name

router = APIRouter()
_can = require_action("residents.anonymize")
_WRITE_LIMIT = "30/minute"


class DeletionRequestOut(BaseModel):
    id: int
    user_id: int
    name: Optional[str]
    phone: Optional[str]
    requested_at: Optional[datetime]
    due_at: Optional[datetime]
    open_requests: int


class RejectIn(BaseModel):
    reason: str = Field(min_length=1, max_length=500)


def _refused(e: svc.DeletionRefused) -> HTTPException:
    status = 404 if e.code == svc.NOT_PENDING else 409
    return HTTPException(status_code=status, detail={"code": e.code})


async def _notify(telegram_id: Optional[int], language: str, key: str, **kw) -> None:
    if not telegram_id or telegram_id < 0:
        return
    text = get_text(key, language=language or "ru", **kw)
    await telegram_send.send_message(telegram_id, text)


@router.get("", response_model=list[DeletionRequestOut])
async def list_deletion_requests(
    db: AsyncSession = Depends(get_db), _user: User = Depends(_can),
):
    return [
        DeletionRequestOut(id=entry.id, user_id=user.id, name=full_name(user), phone=user.phone,
                           requested_at=entry.requested_at, due_at=svc.due_at(entry),
                           open_requests=open_count)
        for entry, user, open_count in await svc.list_pending(db)
    ]


@router.post("/{request_id}/approve")
@limiter.limit(_WRITE_LIMIT)
async def approve_deletion_request(
    request: Request, request_id: int, background: BackgroundTasks,
    db: AsyncSession = Depends(get_db), manager: User = Depends(_can),
):
    try:
        result, language = await svc.approve(db, request_id, manager_id=manager.id)
    except svc.DeletionRefused as e:
        raise _refused(e) from None
    background.add_task(anonymization.cleanup_after_commit, result)
    background.add_task(_notify, result.old_telegram_id, language, "data_deletion.done")
    return {"status": "approved", "user_id": result.user_id}


@router.post("/{request_id}/reject")
@limiter.limit(_WRITE_LIMIT)
async def reject_deletion_request(
    request: Request, request_id: int, body: RejectIn, background: BackgroundTasks,
    db: AsyncSession = Depends(get_db), manager: User = Depends(_can),
):
    reason = body.reason.strip()
    try:
        telegram_id, language = await svc.reject(db, request_id, manager_id=manager.id, reason=reason)
    except svc.DeletionRefused as e:
        raise _refused(e) from None
    background.add_task(_notify, telegram_id, language, "data_deletion.rejected", reason=reason)
    return {"status": "rejected"}
