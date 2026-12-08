"""Сроки хранения данных (A12-09, решение владельца 2026-12-08).

* уведомления пользователей — 1 год (`RETENTION_NOTIFICATIONS_DAYS`);
* закрытые заявки и связанное — 5 лет (`RETENTION_REQUESTS_YEARS`);
* состояния диалогов бота — 7 дней (`FSM_TTL_DAYS`, TTL в RedisStorage, main.py);
* события пропускной системы — 1 год: их таблицы принадлежат access-api
  (роль `access_app_rw`), чистка — там же.

Первый выпуск — режим подсчёта (`RETENTION_DRY_RUN=true` по умолчанию):
задание только пишет в лог, сколько строк попало бы под удаление; включение
удаления — отдельное решение владельца после просмотра чисел.

Вызывается раз в сутки из `api/lifecycle._outbox_retention_loop`; никогда не
бросает (как `outbox_retention`).
"""
import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import delete, func, select

from uk_management_bot.database.models.notification import Notification
from uk_management_bot.database.models.request import Request
from uk_management_bot.utils.workflow_predicates import terminal_status_clause

logger = logging.getLogger(__name__)


async def run_retention(*, dry_run: bool, notifications_days: int, requests_years: int,
                        now: Optional[datetime] = None) -> dict:
    from uk_management_bot.database.session import AsyncSessionLocal

    if AsyncSessionLocal is None:
        return {"error": "db_unavailable"}
    now = now or datetime.now(timezone.utc)
    notif_cutoff = now - timedelta(days=notifications_days)
    req_cutoff = now - timedelta(days=365 * requests_years)
    try:
        async with AsyncSessionLocal() as db:
            notif_where = (Notification.created_at < notif_cutoff,)
            notifications = (await db.execute(
                select(func.count()).select_from(Notification).where(*notif_where))).scalar() or 0
            closed_at = func.coalesce(Request.completed_at, Request.updated_at, Request.created_at)
            requests = (await db.execute(select(func.count()).select_from(Request).where(
                terminal_status_clause(), closed_at < req_cutoff))).scalar() or 0
            deleted = 0
            if not dry_run and notifications:
                deleted = (await db.execute(delete(Notification).where(*notif_where))).rowcount or 0
                await db.commit()
        # ponytail: заявки старше срока только считаются — первые закрытые заявки
        # системы (2026) достигнут 5 лет в 2031; обнуление текста/комментариев и
        # удаление фото через media-service написать до этого (бэклог A12-09, calendar).
        result = {"dry_run": dry_run, "notifications_expired": notifications,
                  "notifications_deleted": deleted, "requests_expired": requests}
        logger.info("Data retention: %s", result)
        return result
    except Exception:
        logger.exception("Data retention failed")
        return {"error": "internal_error"}
