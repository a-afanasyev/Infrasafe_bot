"""Кнопка меню при активном вводе — это команда меню, а не введённый текст (A15-01).

Обработчики ввода (причина отклонения, комментарий к закупу, ответ жителя…) стоят
в порядке роутеров раньше меню и принимали подпись reply-кнопки за текст: «Отклонить»
→ «🔙 Назад» отменяло заявку с причиной «🔙 Назад».

Outer-middleware сообщений выполняется до фильтров: состояние снято — и апдейт идёт
обычным путём, к хендлеру этой кнопки. «Отмену» и «Назад» группы состояний из
``_OWN_EXIT`` обрабатывают сами (возврат на шаг, своя клавиатура) — их не трогаем.
"""
from __future__ import annotations

from typing import Any, Awaitable, Callable

from aiogram.types import Message

from uk_management_bot.utils.button_texts import BUTTON_TEXTS, get_button_texts_for_all_languages

#: Кнопки внутри диалогов: ответ на шаг, а не переход в меню.
_STEP_BUTTONS = frozenset({
    "skip", "skip_documents", "complete_onboarding", "add_more_documents", "complete_without_docs",
})
_EXIT_BUTTONS = frozenset({"cancel", "back", "onboarding_cancel"})

EXIT_TEXTS = frozenset(text for key in _EXIT_BUTTONS for text in BUTTON_TEXTS[key])
MENU_TEXTS = frozenset(
    text for key, texts in BUTTON_TEXTS.items()
    if key not in _STEP_BUTTONS | _EXIT_BUTTONS for text in texts
) | frozenset(get_button_texts_for_all_languages("main_menu.inspector_create"))

#: Группы состояний со своей обработкой «Отмены»/«Назад».
_OWN_EXIT = frozenset({
    "RequestStates", "InspectorRequestStates", "RegistrationStates", "OnboardingStates",
    "AdminPasswordStates", "YardManagementStates", "BuildingManagementStates", "ElevatorStates",
})
#: Шаги тех же групп, которые «Отмену» не разбирают и записали бы её текстом.
_NO_OWN_EXIT_STATES = frozenset({"RequestStates:waiting_clarify_reply"})


def leaves_input(text: str | None, raw_state: str | None) -> bool:
    if not text or not raw_state:
        return False
    if text in MENU_TEXTS:
        return True
    group = raw_state.split(":", 1)[0]
    return text in EXIT_TEXTS and (group not in _OWN_EXIT or raw_state in _NO_OWN_EXIT_STATES)


async def menu_escape_middleware(
    handler: Callable[[Message, dict[str, Any]], Awaitable[Any]], event: Message, data: dict[str, Any],
) -> Any:
    if leaves_input(event.text, data.get("raw_state")):
        await data["state"].clear()
        data = {**data, "raw_state": None}
    return await handler(event, data)
