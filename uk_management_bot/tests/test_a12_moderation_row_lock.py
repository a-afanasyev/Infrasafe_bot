"""A12-P3-01: модерация жителя в боте берёт строку под блокировкой.

Два модератора одновременно (одобрить / заблокировать) иначе читают один и тот
же статус и пишут поверх друг друга. Веб-путь (`services/residents/core.py`)
уже держит строку `FOR UPDATE`; бот-путь — те же три операции `AuthService`.
"""
from unittest.mock import MagicMock

import pytest


def _db_returning(target):
    db = MagicMock()
    q = db.query.return_value.filter.return_value
    q.populate_existing.return_value.with_for_update.return_value.first.return_value = target
    q.first.return_value = target
    return db, q


@pytest.mark.parametrize("method,args,status", [
    ("approve_user", (1, ""), "pending"),
    ("block_user", (1, "spam"), "approved"),
    ("unblock_user", (1, ""), "blocked"),
])
def test_moderation_reads_user_with_row_lock(method, args, status):
    from uk_management_bot.services.auth_service import AuthService

    target = MagicMock(id=7, status=status, roles='["applicant"]', active_role="applicant")
    db, q = _db_returning(target)

    getattr(AuthService(db), method)(target.id, *args)

    # Свежий статус под блокировкой: populate_existing — иначе объект из
    # identity map сессии (карточка, показанная до решения) со старым статусом.
    q.populate_existing.assert_called_once_with()
    q.populate_existing.return_value.with_for_update.assert_called_once_with()
    q.first.assert_not_called()  # чтение без блокировки не должно остаться
