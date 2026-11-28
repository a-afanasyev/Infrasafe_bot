"""Мусорный ввод, отвергнутый драйвером БД, → 422 вместо 500 (A14-03).

Нулевой байт в строке и число вне int32 в идентификаторе доходят до asyncpg,
и тот отклоняет значение: без обработчика любой вошедший пользователь получал
500 и трейсбек в логах. Границы на каждом параметре каждого маршрута закрыли
бы то же самое в сотне мест — здесь одно.

Список причин узкий намеренно. Остальные ошибки базы (в том числе прочие
«data exception» вроде деления на ноль) — сбой сервера: они обязаны остаться
500 и дойти до мониторинга, а не превратиться в «ошибку клиента».
"""
from __future__ import annotations

import logging

from asyncpg.exceptions import (
    CharacterNotInRepertoireError,
    DataError,
    UntranslatableCharacterError,
)
from fastapi import Request, status
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DBAPIError

logger = logging.getLogger(__name__)

#: Сервер отверг строку: байт вне кодировки базы (NUL, непереводимый символ).
_REJECTED_TEXT = (CharacterNotInRepertoireError, UntranslatableCharacterError)
#: Диалект кладёт исключение asyncpg в `orig.__cause__`; глубже цепочку не читаем.
_CAUSE_DEPTH = 4


def _is_bad_input(exc: DBAPIError) -> bool:
    cause: BaseException | None = exc.orig
    for _ in range(_CAUSE_DEPTH):
        if cause is None:
            return False
        if isinstance(cause, _REJECTED_TEXT) or _is_out_of_range(cause):
            return True
        cause = cause.__cause__
    return False


def _is_out_of_range(cause: BaseException) -> bool:
    """asyncpg не смог закодировать аргумент: число вне диапазона типа колонки.

    Ровно `DataError` (не подкласс) с причиной `OverflowError`. Тот же класс с
    `TypeError` — строка вместо числа в НАШЕМ запросе: ошибка кода, остаётся 500.
    """
    return type(cause) is DataError and isinstance(cause.__cause__, OverflowError)


async def _db_error_handler(request: Request, exc: DBAPIError) -> JSONResponse:
    if not _is_bad_input(exc):
        raise exc
    # В лог — шаблон маршрута, не путь и не значение: оба несут пользовательский
    # ввод (раскодированный перевод строки в пути подделал бы строку лога).
    route = getattr(request.scope.get("route"), "path", "?")
    logger.warning("Отклонён ввод, не принятый БД: %s %s", request.method, route)
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, content={"detail": "Invalid input"}
    )


def register_db_error_handlers(app) -> None:
    """Привязать обработчик к приложению (образец — `register_resident_exception_handlers`)."""
    app.add_exception_handler(DBAPIError, _db_error_handler)
