"""Канбан: фильтр и счётчики по специализации (решение владельца 2026-12-11).

Специализация заявки выводится из категории (`get_specialization_for_category`):
«Интернет» — к электрику, «Другое» и неизвестное — к разнорабочему (`repair`),
старые русские подписи категорий резолвятся так же. Счётчики над доской — только
рабочие заявки: «Принято» и «Отменена» в них не входят.
"""
import pytest

from uk_management_bot.database.models.request import Request as RequestModel


async def _seed(db_session, rn: str, user_id: int, status: str, category: str):
    db_session.add(RequestModel(
        request_number=rn, user_id=user_id, category=category, description=f"request {rn}",
        status=status, source="web", media_files=[],
    ))


@pytest.fixture
async def board(db_session, manager_user):
    rows = [
        ("261211-001", "Новая", "plumbing"),
        ("261211-002", "В работе", "Сантехника"),     # legacy-подпись → plumber
        ("261211-003", "Новая", "electricity"),
        ("261211-004", "Новая", "internet"),          # → electrician
        ("261211-005", "Новая", "other"),             # → repair
        ("261211-006", "Принято", "plumbing"),        # терминальная — не в счётчиках
        ("261211-007", "Отменена", "electricity"),    # терминальная — не в счётчиках
    ]
    for rn, status, category in rows:
        await _seed(db_session, rn, manager_user.id, status, category)
    await db_session.commit()


def _numbers(payload) -> set[str]:
    return {r["request_number"] for c in payload["columns"] for r in c["requests"]}


def _col(payload, status):
    return next(c for c in payload["columns"] if c["status"] == status)


@pytest.mark.asyncio
async def test_counts_cover_only_active_requests(client, board):
    payload = (await client.get("/api/v2/requests/kanban")).json()
    counts = payload["specialization_counts"]
    assert counts["plumber"] == 2
    assert counts["electrician"] == 2
    assert counts["repair"] == 1
    assert counts["elevator"] == 0


@pytest.mark.asyncio
async def test_filter_by_one_specialization(client, board):
    payload = (await client.get("/api/v2/requests/kanban", params={"specialization": "plumber"})).json()
    assert _numbers(payload) == {"261211-001", "261211-002", "261211-006"}
    assert _col(payload, "Принято")["count"] == 1
    assert _col(payload, "Отменена")["count"] == 0
    # счётчики — по всей доске, не по фильтру: иначе остальные кнопки показали бы нули
    assert payload["specialization_counts"]["electrician"] == 2


@pytest.mark.asyncio
async def test_filter_by_several_specializations(client, board):
    payload = (await client.get("/api/v2/requests/kanban",
                                params={"specialization": "electrician,repair"})).json()
    assert _numbers(payload) == {"261211-003", "261211-004", "261211-005", "261211-007"}


@pytest.mark.asyncio
async def test_card_carries_specialization(client, board):
    payload = (await client.get("/api/v2/requests/kanban")).json()
    by_number = {r["request_number"]: r for c in payload["columns"] for r in c["requests"]}
    assert by_number["261211-002"]["specialization"] == "plumber"
    assert by_number["261211-004"]["specialization"] == "electrician"
    assert by_number["261211-005"]["specialization"] == "repair"


@pytest.mark.asyncio
async def test_filter_keeps_terminal_count_honest(client, db_session, manager_user, monkeypatch):
    """Колонка «Принято» обрезается лимитом, но count — настоящий и с фильтром."""
    from uk_management_bot.api.requests import router as requests_router
    monkeypatch.setattr(requests_router, "TERMINAL_COLUMN_LIMIT", 2)
    for i in range(5):
        await _seed(db_session, f"261212-{i:03d}", manager_user.id, "Принято", "plumbing")
    await _seed(db_session, "261212-100", manager_user.id, "Принято", "electricity")
    await db_session.commit()

    payload = (await client.get("/api/v2/requests/kanban", params={"specialization": "plumber"})).json()
    accepted = _col(payload, "Принято")
    assert len(accepted["requests"]) == 2
    assert accepted["count"] == 5


@pytest.mark.asyncio
async def test_filter_without_matches_gives_empty_board(client, board):
    payload = (await client.get("/api/v2/requests/kanban", params={"specialization": "elevator"})).json()
    assert _numbers(payload) == set()
    assert all(c["count"] == 0 for c in payload["columns"])


@pytest.mark.asyncio
async def test_unknown_specialization_is_rejected(client, board):
    resp = await client.get("/api/v2/requests/kanban", params={"specialization": "plumber,astronaut"})
    assert resp.status_code == 422
