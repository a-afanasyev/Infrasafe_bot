"""Прокси учёта материалов: браузер → UK API → accounting-api (uk-internal).

Права проверяет ядро, каждый маршрут — своё действие `accounting.*`. При
`ACCOUNTING_MODE=off` весь префикс отвечает 404 — снаружи модуля нет.
⚠️ Префикс `/api/v2/accounting` заявить в edge-allowlist обеих площадок ДО
включения режима. Маршруты операций появляются с этапа 2.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from uk_management_bot.api.accounting.schemas import AccountingStatusOut
from uk_management_bot.api.dependencies import require_action
from uk_management_bot.config.settings import settings
from uk_management_bot.database.models.user import User
from uk_management_bot.integrations.accounting_client import service_request


async def _require_enabled() -> None:
    if settings.ACCOUNTING_MODE == "off":
        raise HTTPException(status_code=404, detail="Not Found")


router = APIRouter(dependencies=[Depends(_require_enabled)])


@router.get("/status", response_model=AccountingStatusOut)
async def accounting_status(user: User = Depends(require_action("accounting.panel"))):
    """Режим учёта и связь с сервисом — первый запрос учётной панели."""
    try:
        await service_request("GET", "/status", user)
    except HTTPException as exc:
        if exc.status_code not in (502, 503):
            raise
        return AccountingStatusOut(mode=settings.ACCOUNTING_MODE, service="unavailable")
    return AccountingStatusOut(mode=settings.ACCOUNTING_MODE, service="ok")
