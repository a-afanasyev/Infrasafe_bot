"""ACC-3: у каждого изменяющего маршрута прокси учёта есть лимит частоты.

Гейт читает регистрацию slowapi (`модуль.функция`), а не текст файла: новый
POST/PUT/DELETE без `@limiter.limit` падает здесь, а не в следующем аудите.
"""
import time

import httpx
import pytest
from fastapi.routing import APIRoute

import uk_management_bot.integrations.accounting_client as client_module
from uk_management_bot.api.accounting import router as router_module
from uk_management_bot.api.rate_limit import limiter
from uk_management_bot.config.settings import settings

WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def test_every_write_route_is_rate_limited():
    missing = sorted(
        f"{sorted(route.methods & WRITE_METHODS)[0]} {route.path}"
        for route in router_module.router.routes
        if isinstance(route, APIRoute) and route.methods & WRITE_METHODS
        and f"{route.endpoint.__module__}.{route.endpoint.__name__}" not in limiter._route_limits
    )
    assert not missing, f"изменяющие маршруты учёта без лимита: {missing}"


@pytest.mark.asyncio
async def test_catalog_write_hits_429(client, manager_user, monkeypatch):
    monkeypatch.setattr(settings, "ACCOUNTING_MODE", "prepare")
    monkeypatch.setattr(settings, "ACCOUNTING_SERVICE_TOKEN", "t" * 32)
    monkeypatch.setattr(settings, "ACCOUNTING_SERVICE_URL", "http://accounting-api.internal:8102/v1")
    real = httpx.AsyncClient
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"id": 1}))
    monkeypatch.setattr(client_module.httpx, "AsyncClient", lambda **kw: real(transport=transport, **kw))

    headers = {"X-Real-IP": f"203.0.113.{((time.monotonic_ns() >> 4) & 0x7F) + 100}"}
    limit = int(router_module.WRITE_RATE_LIMIT.split("/")[0])
    for i in range(limit):
        r = await client.post("/api/v2/accounting/suppliers", json={"name": "ООО Тест"}, headers=headers)
        assert r.status_code == 200, f"вызов {i + 1}: {r.status_code} {r.text}"
    r = await client.post("/api/v2/accounting/suppliers", json={"name": "ООО Тест"}, headers=headers)
    assert r.status_code == 429, r.text
