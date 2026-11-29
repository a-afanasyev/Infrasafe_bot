"""A14-03: мусорный ввод, отвергнутый драйвером БД, — 422, а не 500.

Нулевой байт в строке и число вне int32 в идентификаторе asyncpg отклоняет
как `DataError`; общего обработчика не было, и любой вошедший пользователь
получал 500 с трейсбеком в логах. Прочие ошибки базы обязаны остаться 500 —
это сбой сервера, маскировать его под ошибку клиента нельзя.

Здесь проверяется только отображение исключения в ответ: сам отказ asyncpg
воспроизводится на настоящем PostgreSQL (sqlite такие значения принимает).
"""
from __future__ import annotations

import asyncpg
import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.exc import DBAPIError, IntegrityError

from uk_management_bot.api.db_error_handlers import register_db_error_handlers


def _dbapi_error(cause: BaseException, cls=DBAPIError) -> DBAPIError:
    """Как отдаёт диалект asyncpg: DBAPIError → orig (адаптер) → __cause__ (asyncpg)."""
    orig = RuntimeError("dbapi adapter error")
    orig.__cause__ = cause
    return cls("SELECT 1", {}, orig)


def _encode_error(cause: BaseException) -> asyncpg.exceptions.DataError:
    """Отказ asyncpg закодировать аргумент запроса; причина — что именно не так."""
    error = asyncpg.exceptions.DataError("invalid input for query argument $1")
    error.__cause__ = cause
    return error


_CASES = {
    "out-of-range": _dbapi_error(_encode_error(OverflowError("value out of int32 range"))),
    "type-bug": _dbapi_error(_encode_error(TypeError("'str' object cannot be interpreted as an integer"))),
    "nul-byte": _dbapi_error(asyncpg.exceptions.CharacterNotInRepertoireError("invalid byte sequence")),
    "untranslatable": _dbapi_error(asyncpg.exceptions.UntranslatableCharacterError("no equivalent")),
    "division": _dbapi_error(asyncpg.exceptions.DivisionByZeroError("division by zero")),
    "integrity": _dbapi_error(asyncpg.exceptions.UniqueViolationError("duplicate"), IntegrityError),
    "no-cause": DBAPIError("SELECT 1", {}, RuntimeError("connection lost")),
}


@pytest.fixture
def probe_app() -> FastAPI:
    app = FastAPI()
    register_db_error_handlers(app)

    @app.get("/boom/{case}")
    async def boom(case: str):
        raise _CASES[case]

    return app


async def _get(app: FastAPI, case: str) -> httpx.Response:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get(f"/boom/{case}")


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["out-of-range", "nul-byte", "untranslatable"])
async def test_bad_input_is_422(probe_app, case):
    r = await _get(probe_app, case)
    assert r.status_code == 422, r.text
    assert r.json() == {"detail": "Invalid input"}


@pytest.mark.asyncio
async def test_log_carries_route_template_not_user_input(probe_app, caplog):
    """Путь раскодирован и несёт ввод — в лог идёт шаблон маршрута."""
    with caplog.at_level("WARNING"):
        await _get(probe_app, "nul-byte")
    assert "/boom/{case}" in caplog.text
    assert "nul-byte" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["type-bug", "division", "integrity", "no-cause"])
async def test_server_side_db_errors_stay_500(probe_app, case):
    r = await _get(probe_app, case)
    assert r.status_code == 500, r.text


def test_handler_is_registered_on_the_real_app():
    from uk_management_bot.api.main import app

    assert DBAPIError in app.exception_handlers
