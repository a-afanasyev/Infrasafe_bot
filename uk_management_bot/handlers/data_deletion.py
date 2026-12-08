"""Житель просит удалить свои данные (A12-03, решение владельца 2026-12-08).

Кнопка — под текстом /privacy (там же сказано о праве потребовать удаления).
Двухшаговое подтверждение → запрос в `data_deletion_requests` → уведомление
менеджерам. Решает менеджер в «Жителях» дашборда (обезличивание необратимо).
Все проверки (только житель, нет открытых заявок, один открытый запрос) — в
`services/residents/deletion_requests`, здесь только тексты.
"""
import html
import logging

from aiogram import Bot, F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import select

from uk_management_bot.database.models.user import User
from uk_management_bot.database.session import AsyncSessionLocal
from uk_management_bot.services.feedback_service import manager_recipients_async
from uk_management_bot.services.residents import deletion_requests as svc
from uk_management_bot.utils.helpers import get_text
from uk_management_bot.utils.user_names import display_name

logger = logging.getLogger(__name__)
router = Router()

CB_ASK = "pdel:ask"
CB_YES = "pdel:yes"
CB_NO = "pdel:no"


def ask_keyboard(language: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
        text=get_text("data_deletion.button", language=language), callback_data=CB_ASK)]])


def _confirm_keyboard(language: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=get_text("data_deletion.confirm_yes", language=language),
                             callback_data=CB_YES),
        InlineKeyboardButton(text=get_text("data_deletion.confirm_no", language=language),
                             callback_data=CB_NO),
    ]])


@router.callback_query(F.data == CB_ASK)
async def ask(callback: CallbackQuery, language: str = "ru"):
    await callback.message.answer(get_text("data_deletion.confirm", language=language),
                                  reply_markup=_confirm_keyboard(language))
    await callback.answer()


@router.callback_query(F.data == CB_NO)
async def cancel(callback: CallbackQuery, language: str = "ru"):
    await callback.message.edit_text(get_text("data_deletion.cancelled", language=language))
    await callback.answer()


async def _notify_managers(bot: Bot, session, user: User) -> None:
    name = display_name(user) or f"#{user.id}"
    try:
        for tg_id, lang in await manager_recipients_async(session):
            try:
                await bot.send_message(tg_id, get_text("data_deletion.manager_new", language=lang,
                                                       name=html.escape(name)))
            except Exception:  # noqa: BLE001 — один недоставленный не мешает остальным
                logger.warning("data_deletion: manager %s not notified", tg_id)
    except Exception:  # noqa: BLE001 — запрос уже сохранён, уведомление best-effort
        logger.warning("data_deletion: manager notification failed", exc_info=True)


@router.callback_query(F.data == CB_YES)
async def confirm(callback: CallbackQuery, bot: Bot, language: str = "ru"):
    async with AsyncSessionLocal() as db:
        user = (await db.execute(select(User).where(
            User.telegram_id == callback.from_user.id))).scalar_one_or_none()
        if user is None:
            text = get_text("data_deletion.refused.not_registered", language=language)
        else:
            try:
                await svc.create_request(db, user)
            except svc.DeletionRefused as e:
                text = get_text(f"data_deletion.refused.{e.code}", language=language)
            else:
                text = get_text("data_deletion.created", language=language)
                await _notify_managers(bot, db, user)
    await callback.message.edit_text(text)
    await callback.answer()
