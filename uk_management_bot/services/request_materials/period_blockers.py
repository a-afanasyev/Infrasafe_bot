"""Что мешает закрыть месяц учёта со стороны ядра (И13).

Расход по таким заявкам проведётся датой этого месяца или раньше: заявки
«ждёт склад» (дата нажатия «Готово»), незавершённые posting (их `op_date`),
неразобранные позиции «нет в справочнике» (дата выполнения заявки).
Свои условия (инвентаризация, K5, порядок месяцев) проверяет сервис учёта.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import func, select

from uk_management_bot.database.models.request import Request
from uk_management_bot.database.models.request_material import (
    POSTING_OPEN_STATES, MaterialPosting, RequestMaterialLine,
)
from uk_management_bot.utils.business_time import BUSINESS_TZ


def _month_end_utc(month: date) -> datetime:
    """Начало следующего месяца в бизнес-зоне — граница «до конца месяца» для инстантов."""
    following = (month.replace(day=1) + timedelta(days=32)).replace(day=1)
    return datetime.combine(following, time.min, tzinfo=BUSINESS_TZ).astimezone(timezone.utc)  # aware-UTC: sqlite = PG


async def core_blockers(session_factory, month: date) -> list[dict]:
    end = _month_end_utc(month)
    last_day = (month.replace(day=1) + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    async with session_factory() as db:
        awaiting = await db.scalar(select(func.count(Request.request_number)).where(
            Request.awaiting_stock_at.is_not(None), Request.awaiting_stock_at < end))
        postings = await db.scalar(select(func.count(MaterialPosting.posting_id)).where(
            MaterialPosting.state.in_(POSTING_OPEN_STATES), MaterialPosting.op_date <= last_day))
        unresolved = await db.scalar(select(func.count(RequestMaterialLine.line_id))
                                     .join(Request, Request.request_number == RequestMaterialLine.request_number)
                                     .where(RequestMaterialLine.state == "unresolved", Request.executed_at < end))
    return [{"code": code, "count": count} for code, count in (
        ("awaiting_stock", awaiting), ("postings_unfinished", postings), ("unresolved_lines", unresolved)) if count]
