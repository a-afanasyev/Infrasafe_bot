"""A12-P3-01: лимиты частоты на xlsx-отчёт аналитики и смену роли в профиле.

Лимитер считает обращения к эндпоинту, а не успехи: 422 изнутри эндпоинта
(битый логотип, роль не из списка) тоже расходует квоту — тяжёлая работа и
изменения данных тесту не нужны. IP — свой октет TEST-NET-3 на тест.
"""
import time

import pytest


def _ip(salt: int) -> dict:
    octet = (((time.monotonic_ns() >> 4) & 0xFF) + salt) % 250 + 2
    return {"X-Real-IP": f"203.0.113.{octet}"}


async def _exhaust(call, limit: int):
    for i in range(limit):
        r = await call()
        assert r.status_code != 429, f"вызов {i + 1} упёрся в лимит раньше срока"
    return await call()


@pytest.mark.asyncio
async def test_official_report_is_rate_limited(client):
    from uk_management_bot.api.requests.stats_router import REPORT_RATE_LIMIT

    headers = _ip(17)
    r = await _exhaust(
        lambda: client.post("/api/v2/requests/stats/report", json={"logo": "!!!"}, headers=headers,
                            params={"date_from": "2026-11-01", "date_to": "2026-11-30"}),
        int(REPORT_RATE_LIMIT.split("/")[0]))
    assert r.status_code == 429, r.text


@pytest.mark.asyncio
async def test_role_switch_is_rate_limited(client):
    from uk_management_bot.api.profile.router import ROLE_SWITCH_RATE_LIMIT

    headers = _ip(91)
    r = await _exhaust(
        lambda: client.patch("/api/v2/profile/role", json={"active_role": "nonexistent"}, headers=headers),
        int(ROLE_SWITCH_RATE_LIMIT.split("/")[0]))
    assert r.status_code == 429, r.text
