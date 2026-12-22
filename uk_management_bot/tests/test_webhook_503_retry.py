"""Regression test for FIX-005: HTTP 503 must be retryable, not permanent.

The bug: webhook_sender.send_webhook() returned `retryable=False` for status
503, so the very first 503 from InfraSafe pushed the outbox record to
`failed` instead of retrying. That meant any short InfraSafe outage caused
permanent event loss for every webhook fired during the window.

These tests exercise the full process_outbox() cycle against an aiosqlite
in-memory DB with httpx.AsyncClient.post monkeypatched to return 503, and
assert the record stays `pending` with backoff until attempts reach
INFRASAFE_WEBHOOK_MAX_RETRIES.
"""
from __future__ import annotations

import uuid

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from uk_management_bot.config.settings import settings
from uk_management_bot.database.models.webhook_outbox import WebhookOutbox
from uk_management_bot.database.session import Base
from uk_management_bot.services import webhook_sender


# ---------------------------------------------------------------------------
# Test infrastructure
# ---------------------------------------------------------------------------

class _FakeResponse:
    """Minimal stand-in for httpx.Response used by send_webhook()."""

    def __init__(self, status_code: int, headers: dict[str, str] | None = None) -> None:
        self.status_code = status_code
        self.headers = headers or {}


@pytest_asyncio.fixture
async def sqlite_session_factory(monkeypatch):
    """Spin up an in-memory aiosqlite engine, create tables, expose factory.

    Patches:
      * webhook_sender.AsyncSessionLocal (the symbol used inside process_outbox
        via a local import — but we also patch the source module to be safe).
      * uk_management_bot.database.session.AsyncSessionLocal so the local
        `from ... import AsyncSessionLocal` inside process_outbox picks up
        the test factory.
    """
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    # process_outbox does `from uk_management_bot.database.session import AsyncSessionLocal`
    # at call time, so we patch the attribute on the session module.
    from uk_management_bot.database import session as session_mod
    monkeypatch.setattr(session_mod, "AsyncSessionLocal", factory, raising=False)

    yield factory

    await engine.dispose()


@pytest.fixture
def webhook_settings(monkeypatch):
    """Force webhook config to a known, enabled state for the test."""
    monkeypatch.setattr(settings, "INFRASAFE_WEBHOOK_ENABLED", True, raising=False)
    monkeypatch.setattr(settings, "INFRASAFE_WEBHOOK_URL", "http://infra.test", raising=False)
    monkeypatch.setattr(settings, "INFRASAFE_WEBHOOK_SECRET", "test-secret-32chars-minimum-aaaaaa", raising=False)
    monkeypatch.setattr(settings, "INFRASAFE_USE_NEXT_SECRET", False, raising=False)
    monkeypatch.setattr(settings, "INFRASAFE_WEBHOOK_SECRET_NEXT", "", raising=False)
    monkeypatch.setattr(settings, "INFRASAFE_WEBHOOK_MAX_RETRIES", 3, raising=False)
    return settings


@pytest.fixture
def patch_httpx_503(monkeypatch):
    """Patch httpx.AsyncClient.post to return HTTP 503 every call."""

    async def fake_post(self, url, **kwargs):  # noqa: ARG001 — matching signature
        return _FakeResponse(status_code=503)

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)


async def _seed_pending_record(factory: async_sessionmaker[AsyncSession]) -> int:
    """Insert a single pending webhook_outbox row, return its id."""
    async with factory() as db:
        record = WebhookOutbox(
            event_id=str(uuid.uuid4()),
            event="building.created",
            endpoint="/api/v1/uk-webhooks/building.created",
            payload={"event": "building.created", "building": {"id": 1}},
            status="pending",
            attempts=0,
        )
        db.add(record)
        await db.commit()
        await db.refresh(record)
        return record.id


async def _fetch(factory: async_sessionmaker[AsyncSession], rec_id: int) -> WebhookOutbox:
    async with factory() as db:
        result = await db.execute(select(WebhookOutbox).where(WebhookOutbox.id == rec_id))
        rec = result.scalar_one()
        return rec


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
class TestHttp503Retryable:
    async def test_single_503_keeps_record_pending_and_schedules_retry(
        self,
        sqlite_session_factory,
        webhook_settings,
        patch_httpx_503,
    ):
        """AC: one 503 → status='pending', attempts=1, retry_after set."""
        rec_id = await _seed_pending_record(sqlite_session_factory)

        await webhook_sender.process_outbox()

        rec = await _fetch(sqlite_session_factory, rec_id)
        assert rec.status == "pending", (
            f"503 must remain retryable; got status={rec.status!r} "
            f"(record went to failed after a single 503 — bug FIX-005)"
        )
        assert rec.attempts == 1, f"attempts must be 1 after one cycle, got {rec.attempts}"
        assert rec.retry_after is not None, "retry_after must be scheduled for retryable failure"
        assert rec.last_error and "503" in rec.last_error

    async def test_503_goes_to_failed_only_after_max_retries(
        self,
        sqlite_session_factory,
        webhook_settings,
        patch_httpx_503,
        monkeypatch,
    ):
        """AC: record must reach `failed` only when attempts >= MAX_RETRIES."""
        # Defang retry_after gating so consecutive cycles re-pick the record
        # immediately (the test isn't validating backoff timing).
        from uk_management_bot.services import webhook_sender as ws

        async def _clear_retry_after(factory, rec_id):
            async with factory() as db:
                result = await db.execute(select(WebhookOutbox).where(WebhookOutbox.id == rec_id))
                rec = result.scalar_one()
                rec.retry_after = None
                await db.commit()

        rec_id = await _seed_pending_record(sqlite_session_factory)

        max_retries = settings.INFRASAFE_WEBHOOK_MAX_RETRIES  # 3
        for cycle in range(max_retries - 1):
            await ws.process_outbox()
            rec = await _fetch(sqlite_session_factory, rec_id)
            assert rec.status == "pending", (
                f"cycle {cycle + 1}/{max_retries}: status must stay pending until "
                f"attempts >= MAX_RETRIES, got {rec.status!r} attempts={rec.attempts}"
            )
            assert rec.attempts == cycle + 1
            await _clear_retry_after(sqlite_session_factory, rec_id)

        # Final cycle — attempts will reach MAX_RETRIES and record must fail.
        await ws.process_outbox()
        rec = await _fetch(sqlite_session_factory, rec_id)
        assert rec.attempts == max_retries
        assert rec.status == "failed", (
            f"after attempts={rec.attempts} >= MAX_RETRIES={max_retries} "
            f"record must be `failed`, got {rec.status!r}"
        )


# ---------------------------------------------------------------------------
# Порядок событий одной заявки (совместная проверка с InfraSafe 2026-10-27:
# status_changed эскалации пришёл раньше request.created — пачка уходила gather'ом)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_events_of_one_request_go_in_order_others_in_parallel(
    sqlite_session_factory, webhook_settings, monkeypatch,
):
    import asyncio
    import json
    from datetime import datetime, timedelta, timezone

    base = datetime.now(timezone.utc) - timedelta(minutes=1)
    rows = [("request.created", "R1"), ("request.status_changed", "R1"), ("request.created", "R2")]
    async with sqlite_session_factory() as db:
        for i, (event, number) in enumerate(rows):
            db.add(WebhookOutbox(
                event_id=str(uuid.uuid4()), event=event, endpoint=f"/{event}",
                payload={"event": event, "request": {"request_number": number}},
                status="pending", attempts=0, created_at=base + timedelta(seconds=i),
            ))
        await db.commit()

    log: list[str] = []

    async def fake_post(self, url, **kwargs):  # noqa: ARG001
        body = json.loads(kwargs["content"])
        tag = f"{body['request']['request_number']}:{body['event']}"
        log.append(f"start {tag}")
        # Первое событие R1 медленное: без порядка status_changed его обгонит.
        await asyncio.sleep(0.05 if tag == "R1:request.created" else 0)
        log.append(f"end {tag}")
        return _FakeResponse(status_code=200)

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    await webhook_sender.process_outbox()

    assert log.index("start R1:request.status_changed") > log.index("end R1:request.created")
    # R2 не ждёт R1 — параллельность между заявками сохранена.
    assert log.index("end R2:request.created") < log.index("end R1:request.created")
    async with sqlite_session_factory() as db:
        statuses = (await db.execute(select(WebhookOutbox.status))).scalars().all()
    assert statuses == ["sent"] * 3


@pytest.mark.asyncio
async def test_events_of_one_building_go_in_order(
    sqlite_session_factory, webhook_settings, monkeypatch,
):
    """Payload собран боевым билдером: ключ очереди обязан читаться из него."""
    import asyncio
    import json

    data = {"id": 7, "address": "Дом 7", "yard_name": "Двор"}
    async with sqlite_session_factory() as db:
        # Один commit → одинаковый created_at: порядок держит id.
        for version in (1, 2):
            db.add(webhook_sender._build_outbox_record(
                "building.updated", "/b", {**data, "address": f"Дом v{version}"},
                webhook_sender.EventIdentity(version=version),
            ))
            await db.flush()
        await db.commit()

    log: list[str] = []

    async def fake_post(self, url, **kwargs):  # noqa: ARG001
        name = json.loads(kwargs["content"])["building"]["name"]
        log.append(f"start {name}")
        await asyncio.sleep(0.05 if name == "Дом v1" else 0)
        log.append(f"end {name}")
        return _FakeResponse(status_code=200)

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    await webhook_sender.process_outbox()
    assert log == ["start Дом v1", "end Дом v1", "start Дом v2", "end Дом v2"]


def test_default_retry_window_is_about_30_minutes(monkeypatch):
    """Контракт с InfraSafe 2026-12-22: окно ~30 мин при любой временной ошибке."""
    from uk_management_bot.config.settings import Settings

    monkeypatch.delenv("INFRASAFE_WEBHOOK_MAX_RETRIES", raising=False)
    attempts = Settings().INFRASAFE_WEBHOOK_MAX_RETRIES
    delays = webhook_sender._BACKOFF_DELAYS
    window = sum(delays[min(i, len(delays) - 1)] for i in range(attempts - 1))
    assert 25 * 60 <= window <= 35 * 60
    assert (attempts - 1) * 60 >= 25 * 60  # 503 с Retry-After: 60


def test_partner_limits_and_event_time():
    from datetime import datetime, timezone

    at = datetime(2026, 12, 22, 10, 15, 30, 123987, tzinfo=timezone.utc)
    payload = webhook_sender.build_building_payload(
        "building.created", {"id": 1, "address": "Д" * 300, "yard_name": "Ж" * 200},
        webhook_sender.EventIdentity(repair_run_id="r", snapshot_at=at),
    )
    assert payload["timestamp"] == "2026-12-22T10:15:30.123Z"
    building = payload["building"]
    assert (len(building["name"]), len(building["address"]), len(building["town"])) == (100, 300, 100)


@pytest.mark.asyncio
async def test_backlog_is_sent_below_partner_rate_limit(
    sqlite_session_factory, webhook_settings, monkeypatch,
):
    """Лимит InfraSafe — 60/мин; ожидание в очереди попыток не расходует."""
    async def fake_post(self, url, **kwargs):  # noqa: ARG001
        return _FakeResponse(status_code=200)

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    ids = [await _seed_pending_record(sqlite_session_factory) for _ in range(20)]
    await webhook_sender.process_outbox()
    records = [await _fetch(sqlite_session_factory, i) for i in ids]
    sent = sum(r.status == "sent" for r in records)
    assert 0 < sent * 2 * 7 < 60  # два воркера, до 7 циклов в минутном окне
    assert all(r.attempts == 0 for r in records)


@pytest.mark.asyncio
@pytest.mark.parametrize("header, attempts, low, high", [
    ("30", 10, 55, 65),        # короче нашей паузы — не сокращает окно
    ("120", 0, 115, 125),      # длиннее — соблюдается
    ("9" * 12, 0, 3500, 3605),  # абсурдный — ограничен часом
])
async def test_retry_after_only_extends_backoff(
    sqlite_session_factory, webhook_settings, monkeypatch, header, attempts, low, high,
):
    from datetime import datetime, timezone

    monkeypatch.setattr(settings, "INFRASAFE_WEBHOOK_MAX_RETRIES", 31)

    async def fake_post(self, url, **kwargs):  # noqa: ARG001
        return _FakeResponse(status_code=503, headers={"Retry-After": header})

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    rec_id = await _seed_pending_record(sqlite_session_factory)
    async with sqlite_session_factory() as db:
        (await db.get(WebhookOutbox, rec_id)).attempts = attempts
        await db.commit()
    await webhook_sender.process_outbox()
    rec = await _fetch(sqlite_session_factory, rec_id)
    assert rec.status == "pending"
    delay = (rec.retry_after.replace(tzinfo=timezone.utc) - datetime.now(timezone.utc)).total_seconds()
    assert low <= delay <= high


@pytest.mark.asyncio
async def test_stuck_retries_do_not_block_new_event(
    sqlite_session_factory, webhook_settings, monkeypatch,
):
    async def fake_post(self, url, **kwargs):  # noqa: ARG001
        return _FakeResponse(status_code=200)

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    stuck = [await _seed_pending_record(sqlite_session_factory) for _ in range(20)]
    async with sqlite_session_factory() as db:
        for rec_id in stuck:
            (await db.get(WebhookOutbox, rec_id)).attempts = 1
        await db.commit()
    fresh = await _seed_pending_record(sqlite_session_factory)
    await webhook_sender.process_outbox()
    assert (await _fetch(sqlite_session_factory, fresh)).status == "sent"
