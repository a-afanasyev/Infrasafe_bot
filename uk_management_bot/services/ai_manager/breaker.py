"""Предохранитель ИИ-триажа: N сбоев подряд → окно без вызовов LLM.

Состояние — в Redis, а не в процессе: заявки создаются и ботом, и API
(разные процессы, разные пути dispatch) — per-process счётчики разошлись бы
и слали бы менеджеру дубли. Недоступный Redis трактуется как «закрыт»: LLM
вызываем, в лог — предупреждение; лишний вызов дешевле молчащего ИИ.
Синхронный клиент: триаж живёт в sync-пути dispatch (async — через
``to_thread``).
"""
from __future__ import annotations

import logging
from typing import Any, Optional

from uk_management_bot.config.settings import settings

logger = logging.getLogger(__name__)

FAIL_KEY = "ai:breaker:fail"
OPEN_KEY = "ai:breaker:open"
NOTIFIED_KEY = "ai:breaker:notified"
THRESHOLD = 3
OPEN_TTL = 600
FAIL_TTL = 600
_SOCKET_TIMEOUT = 3

_client: Optional[Any] = None


def _get_client():
    global _client
    if _client is None:
        import redis

        _client = redis.Redis.from_url(
            settings.REDIS_URL,
            decode_responses=True,
            socket_connect_timeout=_SOCKET_TIMEOUT,
            socket_timeout=_SOCKET_TIMEOUT,
        )
    return _client


LLM_BUDGET_KEY = "ai:llm"
LLM_BUDGET_WINDOW = 60


def llm_allowed() -> bool:
    """A12-P3-01: бюджет платных вызовов модели ИИ-менеджера (окно 60 с).

    Тот же атомарный INCR + TTL, что у Group Intake и news-watch. Redis
    недоступен → False: модель не зовём, работает rule-триаж (решение владельца
    2026-12-17). Предохранитель при этом «закрыт» по-прежнему — это разные
    вопросы: breaker про сбои модели, бюджет про расход.
    """
    from uk_management_bot.services.group_intake.pending import _LLM_INCR_LUA

    try:
        count = _get_client().eval(_LLM_INCR_LUA, 1, LLM_BUDGET_KEY, LLM_BUDGET_WINDOW)
        return int(count) <= settings.AI_MANAGER_LLM_PER_MINUTE
    except Exception as e:
        logger.warning("ai_manager.llm_budget: redis unavailable (%s), model not called", type(e).__name__)
        return False


def is_open() -> bool:
    """Открыт ли предохранитель (LLM не вызывать). Redis недоступен → False."""
    try:
        return _get_client().exists(OPEN_KEY) == 1
    except Exception as e:
        logger.warning("ai_manager.breaker: redis unavailable (%s), treating as closed", type(e).__name__)
        return False


def record_failure() -> bool:
    """Учесть сбой LLM. True — предохранитель только что открылся И это
    первое уведомление в окне (вызывающий шлёт менеджеру одно сообщение)."""
    try:
        client = _get_client()
        count = client.incr(FAIL_KEY)
        if client.ttl(FAIL_KEY) < 0:
            client.expire(FAIL_KEY, FAIL_TTL)
        if count < THRESHOLD:
            return False
        client.set(OPEN_KEY, "1", ex=OPEN_TTL)
        return bool(client.set(NOTIFIED_KEY, "1", nx=True, ex=OPEN_TTL))
    except Exception as e:
        logger.warning("ai_manager.breaker: redis unavailable (%s), failure not counted", type(e).__name__)
        return False


def record_success() -> None:
    try:
        _get_client().delete(FAIL_KEY)
    except Exception as e:
        logger.warning("ai_manager.breaker: redis unavailable (%s)", type(e).__name__)


def status() -> Optional[dict]:
    """Состояние для дашборда: открыт ли, сколько секунд до закрытия, сбоев
    в окне. None — Redis недоступен."""
    try:
        client = _get_client()
        return {
            "open": client.exists(OPEN_KEY) == 1,
            "open_ttl": max(int(client.ttl(OPEN_KEY)), 0),
            "failures": int(client.get(FAIL_KEY) or 0),
        }
    except Exception as e:
        logger.warning("ai_manager.breaker: redis unavailable (%s), status unknown", type(e).__name__)
        return None


def reset() -> bool:
    """Снять предохранитель досрочно (страница «Правила ИИ»). False — Redis недоступен."""
    try:
        _get_client().delete(FAIL_KEY, OPEN_KEY, NOTIFIED_KEY)
        return True
    except Exception as e:
        logger.warning("ai_manager.breaker: reset failed (%s)", type(e).__name__)
        return False
