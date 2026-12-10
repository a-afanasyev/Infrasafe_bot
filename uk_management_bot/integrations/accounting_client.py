"""Клиент сервиса учёта материалов (`accounting_service/`, сеть uk-internal).

Сервис доверяет сервисному токену; права проверяет ядро ДО вызова. Автор
уходит в `X-Actor-Id` и снапшотом ФИО в `X-Actor-Name` — сервис ядро не
вызывает (design «Материалы v2», раздел 2).
"""
from __future__ import annotations

import logging
from typing import Any
from urllib.parse import quote

import httpx
from fastapi import HTTPException

from uk_management_bot.config.settings import settings

logger = logging.getLogger(__name__)

TIMEOUT = httpx.Timeout(connect=5.0, read=25.0, write=5.0, pool=5.0)
#: Отказы сервиса, которые пользователь должен увидеть как есть (с кодом причины).
PASS_THROUGH_STATUSES = frozenset({400, 404, 409, 422})
UNAVAILABLE = "accounting_unavailable"


def _actor_name(user) -> str:
    name = " ".join(part for part in (getattr(user, "first_name", None),
                                      getattr(user, "last_name", None)) if part)
    return quote(name or f"user {user.id}")  # заголовки — только ASCII


async def service_request(method: str, path: str, user, **kwargs: Any) -> Any:
    """Запрос в сервис учёта от имени `user`; JSON ответа или HTTPException.

    503 `accounting_unavailable` — сервис не настроен, недоступен или ответил
    5xx; 502 — ответ не JSON; 400/404/409/422 сервиса отдаются с его `detail`.
    Вызывать БЕЗ открытой транзакции БД: запрос идёт до 25 с.
    """
    if not settings.ACCOUNTING_SERVICE_TOKEN:
        raise HTTPException(503, UNAVAILABLE)
    url = f"{settings.ACCOUNTING_SERVICE_URL.rstrip('/')}{path}"
    headers = {"X-Service-Token": settings.ACCOUNTING_SERVICE_TOKEN,
               "X-Actor-Id": str(user.id), "X-Actor-Name": _actor_name(user)}
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False) as client:
            response = await client.request(method, url, headers=headers, **kwargs)
    except httpx.HTTPError as exc:
        # Только тип: сырое исключение httpx может нести URL и заголовки.
        logger.error("accounting %s %s: %s", method, path, type(exc).__name__)
        raise HTTPException(503, UNAVAILABLE) from None
    if response.status_code in PASS_THROUGH_STATUSES:
        try:
            detail = response.json().get("detail", "accounting_refused")
        except (ValueError, AttributeError):
            detail = "accounting_refused"
        raise HTTPException(response.status_code, detail)
    if not response.is_success:
        logger.error("accounting %s %s: статус %s", method, path, response.status_code)
        raise HTTPException(503, UNAVAILABLE)
    try:
        data = response.json()
    except ValueError:
        raise HTTPException(502, "accounting_bad_response") from None
    if isinstance(data, dict) and data.get("low_stock"):
        # 5.1: любое проведение (заявка, без заявки, отходы, разбор, инвентаризация) — одна точка.
        try:
            from uk_management_bot.services.request_materials import low_stock
            low_stock.schedule(data["low_stock"])
        except Exception as exc:  # noqa: BLE001 — проведение уже в сервисе, уведомление best-effort
            logger.warning("low stock: не поставлено в очередь: %s", type(exc).__name__)
    return data
