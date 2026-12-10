"""Удаление и замена фото работ заявки (N7). Логика — `services/request_photos`.

Префикс `/api/v2/requests` (заявлен в edge-allowlist обеих площадок).
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from uk_management_bot.api.dependencies import get_current_user, get_db
from uk_management_bot.api.dependencies_access import check_request_access
from uk_management_bot.api.rate_limit import limiter
from uk_management_bot.database.models.user import User
from uk_management_bot.services.executor_completion import COMPLETION_PHOTO_MAX_BYTES
from uk_management_bot.services.request_photos import (
    PhotoChangeRefused,
    remove_work_photo,
    replace_work_photo,
)

router = APIRouter()

PHOTO_CHANGE_RATE_LIMIT = "20/minute"
REASON_MIN, REASON_MAX = 3, 255  # 255 — лимит archive_reason у media-service


class PhotoReplacedOut(BaseModel):
    media_id: int


@router.delete("/{request_number}/photos/{media_id}", status_code=204)
@limiter.limit(PHOTO_CHANGE_RATE_LIMIT)
async def delete_work_photo(
    request: Request,
    request_number: str,
    media_id: int,
    reason: str = Query(..., min_length=REASON_MIN, max_length=REASON_MAX),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Удалить фото работ («до» / «после») с причиной: архив + запись в журнал.

    Менеджер — любое; мастер — своё и до выполнения. Ответы: 204; 403
    `not_allowed`; 404 `photo_not_found`; 409 `invalid_status` /
    `last_required_photo` (в выполненной заявке — только заменой) /
    `photo_published`; 503 `media_unavailable`.
    """
    req = await check_request_access(request_number, db, user)
    try:
        await remove_work_photo(db, user, req, media_id, reason.strip())
    except PhotoChangeRefused as exc:
        raise HTTPException(status_code=exc.http_status, detail=exc.code)


@router.put("/{request_number}/photos/{media_id}", response_model=PhotoReplacedOut)
@limiter.limit(PHOTO_CHANGE_RATE_LIMIT)
async def replace_photo(
    request: Request,
    request_number: str,
    media_id: int,
    photo: UploadFile = File(..., description="Новое фото: JPEG/PNG, до 8 МиБ"),
    reason: str = Form(..., min_length=REASON_MIN, max_length=REASON_MAX),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Заменить фото работ одной операцией: новое той же группы, старое — в архив.

    Ответы как у удаления, плюс 409 `same_photo` / `duplicate_photo`,
    413/415/422 — фото, 502 `media_rejected`.
    """
    req = await check_request_access(request_number, db, user)
    photo_bytes = await photo.read(COMPLETION_PHOTO_MAX_BYTES + 1)
    try:
        new_id = await replace_work_photo(db, user, req, media_id, reason.strip(), photo_bytes)
    except PhotoChangeRefused as exc:
        raise HTTPException(status_code=exc.http_status, detail=exc.code)
    return PhotoReplacedOut(media_id=new_id)
