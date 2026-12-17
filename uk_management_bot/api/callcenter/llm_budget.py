"""A12-P3-01: общий бюджет вызовов модели для колл-центра.

Подсказка адреса и проверка заявки ограничены лимитером по IP (20/мин), но
общего потолка платных вызовов не было: несколько диспетчеров или подбор с
разных адресов жгли счёт провайдера. Ключ ГЛОБАЛЬНЫЙ — один бюджет на все
воркеры API. Механизм — общий оконный счётчик Group Intake (INCR + TTL одной
Lua-операцией); Redis недоступен → False (fail-closed), форма работает без ИИ.
"""
from __future__ import annotations

from uk_management_bot.config.settings import settings
from uk_management_bot.services.group_intake.pending import window_allowed

KEY = "cc:llm"
WINDOW_SECONDS = 60


async def callcenter_llm_allowed() -> bool:
    """Можно ли сделать ещё один платный вызов модели из колл-центра."""
    return await window_allowed(KEY, settings.CALLCENTER_LLM_PER_MINUTE, WINDOW_SECONDS)
