"""Менеджер: приёмка/отклонение/уточнение/закуп/выполнение/удаление заявок."""
import asyncio
from aiogram import F
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.fsm.context import FSMContext
from sqlalchemy.orm import Session

from uk_management_bot.services.admin_handler_service import AdminHandlerService
from uk_management_bot.keyboards.admin import (
    get_manager_main_keyboard,
    get_assignment_type_keyboard,
)
from uk_management_bot.utils.constants import (
    REQUEST_STATUS_NEW,
    REQUEST_STATUS_IN_PROGRESS,
    REQUEST_STATUS_CANCELLED,
)

import html
import logging
from uk_management_bot.utils.helpers import get_text
from uk_management_bot.keyboards.requests import resolve_category_key, get_category_display
from uk_management_bot.database.models.user import User
from uk_management_bot.utils.auth_helpers import has_admin_access
from uk_management_bot.utils.business_time import fmt_datetime
from uk_management_bot.utils.datetime_utils import utc_now
from uk_management_bot.utils.user_names import full_name
from datetime import datetime, timezone

from ._router import router

from .shared import (
    _ACCEPT_REQUEST_NUMBER_RE,
    _PURCHASE_REQUEST_NUMBER_RE,
    ManagerStates,
)

from .lists import _render_manager_request_list
from .shared import close_prompt, delete_admin_ids, remember_prompt

logger = logging.getLogger(__name__)


# ===== ОБРАБОТЧИКИ ДЕЙСТВИЙ С ЗАЯВКАМИ ДЛЯ МЕНЕДЖЕРОВ =====

@router.callback_query(F.data.regexp(_ACCEPT_REQUEST_NUMBER_RE))
async def handle_accept_request(callback: CallbackQuery, db: Session, roles: list = None, active_role: str = None, user: User = None, language: str = "ru"):
    """Обработка принятия заявки менеджером - показ выбора типа назначения"""
    try:
        lang = language
        logger.info(f"Обработка принятия заявки менеджером {callback.from_user.id}")

        # Проверяем права доступа
        if not has_admin_access(roles=roles, user=user):
            await callback.answer(get_text("admin.handlers.no_access_actions", language=lang), show_alert=True)
            return

        request_number = callback.data.replace("accept_", "")

        # Статус здесь НЕ меняется. Раньше стоял канон-переход Новая→В работе с
        # пустым payload («менеджер взял заявку»), а исполнителя он выбирал уже
        # следующим шагом — то есть между двумя нажатиями заявка висела
        # «В работе» без исполнителя, и если менеджер не доводил дело до конца,
        # оставалась ничьей навсегда. Инвариант «В работе ⟺ есть исполнитель»
        # (решение владельца 2026-08-17): статус двигает само назначение —
        # MANAGER_ASSIGN с исполнителем, либо ASSIGN_GROUP, который оставляет
        # заявку «Новой». Здесь — только выбор типа назначения.
        svc = AdminHandlerService(db)
        request = svc.get_request_by_number(request_number)
        if not request:
            await callback.answer(get_text("admin.handlers.request_not_found", language=lang), show_alert=True)
            return

        # Показываем выбор типа назначения
        await callback.message.edit_text(
            get_text("admin.handlers.request_accepted_choose_assignment", language=lang).format(
                request_number=request_number,
                category=get_category_display(resolve_category_key(request.category), language=lang),
                address=html.escape(request.address or "")
            ),
            reply_markup=get_assignment_type_keyboard(request_number),
            parse_mode="HTML"
        )

        logger.info(f"Заявка {request_number} принята менеджером {callback.from_user.id}, ожидание выбора типа назначения")

    except Exception as e:
        logger.error(f"Ошибка обработки принятия заявки менеджером: {e}")
        await callback.answer(get_text("admin.handlers.error_occurred", language=lang), show_alert=True)


@router.callback_query(F.data.startswith("mgr_deny_"))
async def handle_deny_request(callback: CallbackQuery, state: FSMContext, db: Session, roles: list = None, active_role: str = None, user: User = None, language: str = "ru"):
    """Обработка отклонения заявки менеджером"""
    try:
        lang = language
        logger.info(f"Обработка отклонения заявки менеджером {callback.from_user.id}")

        # Проверяем права доступа
        if not has_admin_access(roles=roles, user=user):
            await callback.answer(get_text("admin.handlers.no_access_actions", language=lang), show_alert=True)
            return

        request_number = callback.data.replace("mgr_deny_", "")

        # Получаем заявку
        request = AdminHandlerService(db).get_request_by_number(request_number)
        if not request:
            await callback.answer(get_text("admin.handlers.request_not_found", language=lang), show_alert=True)
            return

        # Запрашиваем причину отклонения
        await callback.message.edit_text(
            get_text("admin.handlers.deny_request_prompt", language=lang).format(
                request_number=request_number,
                category=get_category_display(resolve_category_key(request.category), language=lang),
                address=html.escape(request.address or "")
            ),
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text=get_text("admin.handlers.btn_cancel", language=lang), callback_data=f"mview_{request_number}")]
            ])
        )

        # Сохраняем номер заявки в состоянии для отклонения
        await state.update_data(deny_request_number=request_number)
        await remember_prompt(callback, state)
        
        # Устанавливаем состояние ожидания причины отклонения
        await state.set_state(ManagerStates.cancel_reason)
        
        logger.info(f"Запрошена причина отклонения заявки {request_number} менеджером {callback.from_user.id}")
        
    except Exception as e:
        logger.error(f"Ошибка обработки отклонения заявки менеджером: {e}")
        await callback.answer(get_text("admin.handlers.error_occurred", language=lang), show_alert=True)


@router.callback_query(F.data.startswith("clarify_"))
async def handle_clarify_request(callback: CallbackQuery, state: FSMContext, db: Session, roles: list = None, active_role: str = None, user: User = None, language: str = "ru"):
    """Обработка запроса уточнения по заявке"""
    try:
        lang = language
        logger.info(f"Обработка запроса уточнения по заявке менеджером {callback.from_user.id}")

        # Проверяем права доступа
        if not has_admin_access(roles=roles, user=user):
            await callback.answer(get_text("admin.handlers.no_access_actions", language=lang), show_alert=True)
            return

        request_number = callback.data.replace("clarify_", "")

        # Получаем заявку
        request = AdminHandlerService(db).get_request_by_number(request_number)
        if not request:
            await callback.answer(get_text("admin.handlers.request_not_found", language=lang), show_alert=True)
            return

        # Проверяем, что заявка не отменена
        if request.status == REQUEST_STATUS_CANCELLED:
            await callback.answer(get_text("admin.handlers.cannot_clarify_cancelled", language=lang), show_alert=True)
            return
        
        # Сохраняем номер заявки в состоянии
        await state.update_data(request_number=request_number)
        await remember_prompt(callback, state)
        
        # Запрашиваем текст уточнения
        await callback.message.edit_text(
            get_text("admin.handlers.clarify_prompt", language=lang).format(
                request_number=request_number,
                category=get_category_display(resolve_category_key(request.category), language=lang),
                address=html.escape(request.address or "")
            ),
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text=get_text("common.cancel", language=lang), callback_data="cancel_clarification")]
            ])
        )
        
        # Устанавливаем состояние ожидания текста уточнения
        await state.set_state(ManagerStates.waiting_for_clarification_text)
        
        logger.info(f"Запрошен текст уточнения для заявки {request_number} менеджером {callback.from_user.id}")
        
    except Exception as e:
        # BUG-BOT-022: ранее логировалось без stack-trace, что затрудняло диагностику.
        logger.error(f"Ошибка обработки запроса уточнения: {e}", exc_info=True)
        await callback.answer(get_text("admin.handlers.error_occurred", language=lang), show_alert=True)


@router.callback_query(F.data == "cancel_clarification")
async def handle_cancel_clarification(callback: CallbackQuery, state: FSMContext, db: Session, roles: list = None, active_role: str = None, user: User = None, language: str = "ru"):
    """Отмена уточнения.

    BUG-BOT-035: раньше звался `handle_manager_back_to_list`, который безусловно
    парсил `mreq_back_` из callback.data == "cancel_clarification" → IndexError.
    Теперь: явный guard прав, request_number берём из FSM до clear(), рендер
    списка через render-only helper.
    """
    lang = language

    # Guard прав явно (у cancel-callback своей проверки не было)
    if not has_admin_access(roles=roles, user=user):
        await callback.answer(get_text("admin.handlers.no_access_actions", language=lang), show_alert=True)
        return

    try:
        data = await state.get_data()
        request_number = data.get("request_number")
        await state.clear()

        await _render_manager_request_list(callback, db, request_number, lang)
        await callback.answer(get_text("admin.handlers.clarification_cancelled", language=lang))

    except Exception as e:
        logger.error(f"Ошибка отмены уточнения: {e}", exc_info=True)
        await callback.answer(get_text("admin.handlers.error_occurred", language=lang), show_alert=True)


@router.callback_query(F.data.regexp(_PURCHASE_REQUEST_NUMBER_RE))
async def handle_purchase_request(callback: CallbackQuery, state: FSMContext, db: Session, roles: list = None, active_role: str = None, user: User = None, language: str = "ru"):
    """Обработка перевода заявки в статус 'Закуп' менеджером"""
    try:
        lang = language
        logger.info(f"Обработка перевода заявки в закуп менеджером {callback.from_user.id}")

        # Проверяем права доступа
        if not has_admin_access(roles=roles, user=user):
            await callback.answer(get_text("admin.handlers.no_access_actions", language=lang), show_alert=True)
            return

        request_number = callback.data.replace("purchase_", "")

        # Получаем заявку
        request = AdminHandlerService(db).get_request_by_number(request_number)
        if not request:
            await callback.answer(get_text("admin.handlers.request_not_found", language=lang), show_alert=True)
            return

        # Формируем текст с учетом истории закупок
        prompt_text = get_text("admin.handlers.purchase_transfer_header", language=lang) + "\n\n"

        # Проверяем, есть ли история предыдущих закупок
        if request.purchase_history:
            prompt_text += get_text("admin.handlers.purchase_history_found", language=lang) + "\n"

            # Показываем последние данные из истории
            history_lines = request.purchase_history.split('\n')
            last_requested = None
            last_comment = None

            for i in range(len(history_lines) - 1, -1, -1):
                line = history_lines[i].strip()
                if line.startswith("Запрошенные материалы:") and not last_requested:
                    last_requested = line.replace("Запрошенные материалы:", "").strip()
                elif line.startswith("Комментарий менеджера:") and not last_comment:
                    last_comment = line.replace("Комментарий менеджера:", "").strip()

                if last_requested and last_comment:
                    break

            not_specified = get_text("admin.handlers.not_specified", language=lang)
            no_comments = get_text("admin.handlers.no_comments", language=lang)
            if last_requested and last_requested != "Не указано" and last_requested != not_specified:
                prompt_text += get_text("admin.handlers.purchase_last_materials", language=lang).format(materials=html.escape(last_requested)) + "\n"
            if last_comment and last_comment != "Без комментариев" and last_comment != no_comments:
                prompt_text += get_text("admin.handlers.purchase_last_comment", language=lang).format(comment=html.escape(last_comment)) + "\n"

            prompt_text += "\n"

        prompt_text += get_text("admin.handlers.purchase_enter_materials", language=lang)
        
        # Запрашиваем список материалов
        from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
        await callback.message.edit_text(
            prompt_text,
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text=get_text("admin.handlers.btn_cancel", language=lang), callback_data=f"mview_{request_number}")]
            ])
        )

        # Сохраняем состояние
        from uk_management_bot.states.request_status import RequestStatusStates
        
        # Получаем контекст состояния
        try:
            await state.update_data(
                request_number=request_number,
                action="purchase_materials_admin"
            )
            await state.set_state(RequestStatusStates.waiting_for_materials)
        except Exception as e:
            logger.error(f"Ошибка установки состояния: {e}")
            await callback.answer(get_text("admin.handlers.error_processing", language=lang), show_alert=True)

        await callback.answer()

        logger.info(f"Заявка {request_number} переведена в закуп менеджером {callback.from_user.id}")

    except Exception as e:
        logger.error(f"Ошибка обработки перевода в закуп менеджером: {e}")
        await callback.answer(get_text("admin.handlers.error_occurred", language=lang), show_alert=True)


async def _notify_status_change(bot, request_number: str, outcome) -> None:
    """Post-commit как у API: жителю и исполнителю — по матрице интентов, плюс канал.

    Переход уже закоммичен: сбой уведомления только логируется."""
    from uk_management_bot.database.session import run_db
    from uk_management_bot.handlers.request_acceptance import _collect_status_change_notifications
    from uk_management_bot.services.workflow_notifications import (
        send_channel_status_text, send_notify_messages)
    try:
        messages, channel_text = await run_db(lambda s: _collect_status_change_notifications(
            s, request_number, outcome, outcome.public_status))
        await send_notify_messages(bot, messages)
        await send_channel_status_text(bot, channel_text, request_number)
    except Exception as e:
        logger.warning(f"Уведомление о смене статуса {request_number} не отправлено: {type(e).__name__}")


@router.callback_query(F.data.startswith("mgr_complete_"))
async def handle_complete_request(callback: CallbackQuery, db: Session, roles: list = None, active_role: str = None, user: User = None, language: str = "ru"):
    """Завершение заявки менеджером (канон PR2a-7: MANAGER_COMPLETE → Выполнена).

    Менеджерский shortcut-аналог EXECUTOR_COMPLETE: единый layer владеет
    транзакцией (status→Выполнена, is_returned=False, audit, webhook). Допустим
    из В работе/Закуп/Уточнение; из прочих статусов run_command отклонит.
    """
    try:
        lang = language
        logger.info(f"Обработка завершения заявки менеджером {callback.from_user.id}")

        # Проверяем права доступа
        if not has_admin_access(roles=roles, user=user):
            await callback.answer(get_text("admin.handlers.no_access_actions", language=lang), show_alert=True)
            return

        request_number = callback.data.replace("mgr_complete_", "")

        from uk_management_bot.database.session import SessionLocal
        from uk_management_bot.services.workflow_runner import (
            run_command_sync, RequestNotFound)
        from uk_management_bot.utils.request_workflow import (
            Action, ActionCommand, PrincipalRef, NotAuthorized, WorkflowError,
            PhotoFactsUnavailable, PhotosRequired)
        from uk_management_bot.services.photo_rules import photo_facts_for
        command = ActionCommand(
            f"mgr-complete-{request_number}", Action.MANAGER_COMPLETE, {})
        try:
            outcome = await asyncio.to_thread(
                run_command_sync,
                SessionLocal, request_number,
                PrincipalRef(kind="user", user_id=(user.id if user else None),
                             source="telegram"),
                command,
                # Правило фото: сеть — до транзакции sync-раннера.
                photos=await photo_facts_for(command, request_number),
            )
        except PhotosRequired:
            await callback.answer(get_text("requests.photos_required", language=lang), show_alert=True)
            return
        except PhotoFactsUnavailable:
            await callback.answer(get_text("requests.photos_check_unavailable", language=lang), show_alert=True)
            return
        except RequestNotFound:
            await callback.answer(get_text("admin.handlers.request_not_found", language=lang), show_alert=True)
            return
        except NotAuthorized:
            await callback.answer(get_text("admin.handlers.no_access_actions", language=lang), show_alert=True)
            return
        except WorkflowError as e:
            logger.info(f"MANAGER_COMPLETE отклонён для {request_number}: {e}")
            await callback.answer(get_text("admin.handlers.cannot_complete_status", language=lang), show_alert=True)
            return

        await callback.answer(get_text("admin.handlers.request_marked_completed", language=lang))
        await _notify_status_change(callback.bot, request_number, outcome)

        # run_command коммитит в отдельной сессии — сбрасываем кэш middleware-сессии
        # перед перечитыванием списка заявок. BUG-BOT-035: рендер списка через
        # render-only helper с request_number; ошибка рендера после уже отправленного
        # success-answer только логируется (без повторного callback.answer).
        db.expire_all()
        try:
            await _render_manager_request_list(callback, db, request_number, lang)
        except Exception as render_err:
            logger.error(f"Ошибка ре-рендера списка после завершения {request_number}: {render_err}", exc_info=True)

        logger.info(f"Заявка {request_number} отмечена как выполненная менеджером {callback.from_user.id}")

    except Exception as e:
        logger.error(f"Ошибка обработки завершения заявки менеджером: {e}")
        await callback.answer(get_text("admin.handlers.error_occurred", language=lang), show_alert=True)


@router.callback_query(F.data.startswith("mgr_delete_"))
async def handle_delete_request(callback: CallbackQuery, db: Session, roles: list = None, active_role: str = None, user: User = None, language: str = "ru"):
    """Обработка удаления заявки администратором (только для админов!)"""
    try:
        lang = language
        logger.info(f"Попытка удаления заявки пользователем {callback.from_user.id}")

        # Проверяем права доступа - ТОЛЬКО АДМИНИСТРАТОРЫ могут удалять заявки
        admin_ids = delete_admin_ids()
        if callback.from_user.id not in admin_ids:
            await callback.answer(get_text("admin.handlers.delete_admin_only", language=lang), show_alert=True)
            logger.warning(f"Пользователь {callback.from_user.id} попытался удалить заявку без прав администратора")
            return
        
        request_number = callback.data.replace("mgr_delete_", "")

        svc = AdminHandlerService(db)
        # Получаем заявку
        request = svc.get_request_by_number(request_number)
        if not request:
            await callback.answer(get_text("admin.handlers.request_not_found", language=lang), show_alert=True)
            return

        # Каскадное удаление связанных записей + самой заявки (один commit)
        svc.delete_request_cascade(request, request_number)

        await callback.answer(get_text("admin.handlers.request_deleted", language=lang))

        # Возвращаемся к списку заявок. BUG-BOT-035: render-only helper с
        # request_number (заявка удалена → helper покажет активные по fallback);
        # ошибка рендера после success-answer только логируется.
        try:
            await _render_manager_request_list(callback, db, request_number, lang)
        except Exception as render_err:
            logger.error(f"Ошибка ре-рендера списка после удаления {request_number}: {render_err}", exc_info=True)

        logger.info(f"Заявка {request_number} удалена менеджером {callback.from_user.id}")

    except Exception as e:
        logger.error(f"Ошибка обработки удаления заявки менеджером: {e}")
        await callback.answer(get_text("admin.handlers.error_occurred", language=lang), show_alert=True)


@router.message(ManagerStates.waiting_for_clarification_text)
async def handle_clarification_text(message: Message, state: FSMContext, db: Session, roles: list = None, active_role: str = None, user: User = None, language: str = "ru"):
    """Обработка текста уточнения от менеджера"""
    try:
        lang = language
        logger.info(f"Получен текст уточнения от менеджера {message.from_user.id}")

        # Проверяем права доступа
        if not has_admin_access(roles=roles, user=user):
            await message.answer(get_text("admin.handlers.no_access_actions", language=lang))
            await state.clear()
            return

        # Получаем данные из состояния
        data = await state.get_data()
        request_number = data.get("request_number")

        if not request_number:
            await message.answer(get_text("admin.handlers.error_request_not_found_state", language=lang))
            await state.clear()
            return

        svc = AdminHandlerService(db)
        # Получаем заявку
        request = svc.get_request_by_number(request_number)
        if not request:
            await message.answer(get_text("admin.handlers.request_not_found", language=lang))
            await state.clear()
            return

        # Получаем текст уточнения
        clarification_text = message.text.strip()
        
        if not clarification_text:
            await message.answer(get_text("admin.handlers.clarification_empty", language=lang))
            return
        
        # Формируем имя менеджера
        manager_name = full_name(user)
        if not manager_name:
            manager_name = get_text("admin.handlers.manager_by_id", language=lang).format(telegram_id=user.telegram_id)

        # Формируем форматированное примечание уточнения
        timestamp = fmt_datetime(utc_now())
        new_note = get_text("admin.handlers.clarification_note_header", language=lang).format(timestamp=timestamp) + "\n"
        new_note += f"👨‍💼 {manager_name}:\n"  # html-raw: пишется в notes
        new_note += f"{clarification_text}"  # html-raw: пишется в notes

        # Каноническая проводка (PR2a-7): из Новая/В работе уточнение —
        # переход CLARIFY_REQUEST через единый layer (status→Уточнение, notes
        # APPEND, audit, webhook в одной транзакции). Из прочих статусов
        # канон-ребра нет — дописываем только примечание, статус не трогаем
        # (раньше он ошибочно сбрасывался в «Уточнение», затирая Закуп/возврат).
        from uk_management_bot.utils.request_workflow import (
            Action, ActionCommand, PrincipalRef, NotAuthorized, WorkflowError)
        if request.status in (REQUEST_STATUS_NEW, REQUEST_STATUS_IN_PROGRESS):
            from uk_management_bot.database.session import SessionLocal
            from uk_management_bot.services.workflow_runner import (
                run_command_sync, RequestNotFound)
            try:
                outcome = await asyncio.to_thread(
                    run_command_sync,
                    SessionLocal, request_number,
                    PrincipalRef(kind="user", user_id=(user.id if user else None),
                                 source="telegram"),
                    ActionCommand(
                        f"clarify-{request_number}",
                        Action.CLARIFY_REQUEST,
                        {"question": clarification_text, "notes": "\n\n" + new_note},
                    ),
                )
            except RequestNotFound:
                await message.answer(get_text("admin.handlers.request_not_found", language=lang))
                await state.clear()
                return
            except NotAuthorized:
                await message.answer(get_text("admin.handlers.no_access_actions", language=lang))
                await state.clear()
                return
            except WorkflowError as e:
                logger.info(f"CLARIFY_REQUEST отклонён для {request_number}: {e}")
                await message.answer(get_text("admin.handlers.error_sending_clarification", language=lang))
                await state.clear()
                return
            # run_command коммитит в отдельной сессии — сбрасываем кэш middleware
            svc.expire_all()
            # AUD6-P1-6: канон-переход уведомляет матрицей интентов — той же,
            # что API-путь (текст вопроса едет в clarification_text, шаблон
            # общий). Прежняя inline-отправка отсюда снята: вместе с разбором
            # интентов она давала бы жителю два сообщения (см. docstring
            # workflow_notifications).
            from uk_management_bot.services.workflow_notifications import (
                dispatch_notify_intents_sync,
            )
            await dispatch_notify_intents_sync(
                db, request.request_number, outcome.post_commit_intents,
                bot=message.bot, clarification_text=clarification_text,
            )
        else:
            # вне канон-перехода: дописываем только примечание, статус не меняем
            svc.append_clarification_note(
                request, new_note, datetime.now(timezone.utc)
            )
            # Интентов здесь НЕТ (перехода не было) — единственный путь донести
            # вопрос до жителя остаётся ручным. html.escape обязателен: бот в
            # parse_mode=HTML, адрес/вопрос — свободный текст (A6-P2-07).
            try:
                import html as _html

                from uk_management_bot.services.notification_service import send_to_user

                user_obj = svc.get_user_by_id(request.user_id)
                if user_obj and user_obj.telegram_id:
                    # escape и на category: fallback get_category_display для
                    # неизвестного ключа отдаёт сырое значение из БД (см.
                    # workflow_notifications._render_text — та же точка).
                    notification_text = get_text("admin.handlers.notify_user_clarification", language=lang).format(
                        request_number=request.request_number,
                        category=_html.escape(get_category_display(resolve_category_key(request.category), language=lang)),
                        address=_html.escape(request.address or ""),
                        clarification_text=_html.escape(clarification_text)
                    )
                    await send_to_user(message.bot, user_obj.telegram_id, notification_text)
                logger.info(f"Уведомление об уточнении отправлено пользователю {request.user_id}")
            except Exception as e:
                logger.error(f"Ошибка отправки уведомления об уточнении: {e}")


        # Подтверждаем менеджеру
        done = get_text("admin.handlers.clarification_sent", language=lang).format(
            request_number=request.request_number,
            text_preview=html.escape(clarification_text[:100]) + ('...' if len(clarification_text) > 100 else '')
        )
        # Итог — в исходное сообщение (бывшую карточку), новым — только если не вышло.
        if not await close_prompt(message, state, done):
            await message.answer(done)
        
        # Очищаем состояние
        await state.clear()
        
        logger.info(f"Уточнение по заявке {request_number} добавлено менеджером {message.from_user.id}")
        
    except Exception as e:
        logger.error(f"Ошибка обработки текста уточнения: {e}")
        await message.answer(get_text("admin.handlers.error_sending_clarification", language=lang))
        await state.clear()


@router.message(ManagerStates.cancel_reason)
async def handle_cancel_reason_text(message: Message, state: FSMContext, db: Session, roles: list = None, active_role: str = None, user: User = None, language: str = "ru"):
    """Обработка причины отклонения заявки"""
    try:
        lang = language
        logger.info(f"Получена причина отклонения от менеджера {message.from_user.id}")

        # Проверяем права доступа
        if not has_admin_access(roles=roles, user=user):
            await message.answer(get_text("admin.handlers.no_access_actions", language=lang))
            await state.clear()
            return

        # Получаем данные из состояния
        data = await state.get_data()
        request_number = data.get("deny_request_number")

        if not request_number:
            await message.answer(get_text("admin.handlers.error_request_not_found_state", language=lang))
            await state.clear()
            return

        # Получаем заявку
        request = AdminHandlerService(db).get_request_by_number(request_number)
        if not request:
            await message.answer(get_text("admin.handlers.request_not_found", language=lang))
            await state.clear()
            return

        # Получаем причину отклонения
        cancel_reason = message.text.strip()
        
        if not cancel_reason:
            await message.answer(get_text("admin.handlers.cancel_reason_empty", language=lang))
            return
        
        # Формируем имя менеджера
        manager_name = full_name(user)
        if not manager_name:
            manager_name = get_text("admin.handlers.manager_by_id", language=lang).format(telegram_id=user.telegram_id)

        # Каноническая отмена (PR2a-6): CANCEL через единый layer. Причина →
        # audit (reason); форматированное примечание дописывается в notes
        # (Op.APPEND) внутри run_command.
        cancel_note = get_text("admin.handlers.cancel_note_text", language=lang).format(
            manager_name=manager_name,  # html-raw: пишется в notes
            cancel_date=fmt_datetime(utc_now()),
            cancel_reason=cancel_reason  # html-raw: пишется в notes
        )
        from uk_management_bot.database.session import SessionLocal
        from uk_management_bot.services.workflow_runner import (
            run_command_sync, RequestNotFound)
        from uk_management_bot.utils.request_workflow import (
            Action, ActionCommand, PrincipalRef, WorkflowError)
        try:
            outcome = await asyncio.to_thread(
                run_command_sync,
                SessionLocal, request_number,
                PrincipalRef(kind="user", user_id=(user.id if user else None),
                             source="telegram"),
                ActionCommand(
                    f"cancel-{request_number}",
                    Action.CANCEL,
                    {"reason": cancel_reason, "notes": "\n\n" + cancel_note},
                ),
            )
        except RequestNotFound:
            await message.answer(get_text("admin.handlers.request_not_found", language=lang))
            await state.clear()
            return
        except WorkflowError as e:
            logger.info(f"CANCEL отклонён для {request_number}: {e}")
            await message.answer(get_text("admin.handlers.error_denying_request", language=lang))
            await state.clear()
            return

        await _notify_status_change(message.bot, request_number, outcome)

        # Подсказка с «Отменой» больше не нужна; сам итог идёт новым сообщением —
        # он возвращает меню менеджера, а reply-клавиатуру правкой не передать.
        await close_prompt(message, state)
        await message.answer(
            get_text("admin.handlers.request_denied", language=lang).format(
                request_number=request_number,
                cancel_reason=html.escape(cancel_reason)
            ),
            reply_markup=get_manager_main_keyboard(language=lang)
        )

        # Очищаем состояние
        await state.clear()

        logger.info(f"Заявка {request_number} отклонена менеджером {message.from_user.id} с причиной: {cancel_reason}")
        
    except Exception as e:
        logger.error(f"Ошибка обработки причины отклонения: {e}")
        await message.answer(get_text("admin.handlers.error_denying_request", language=lang))
        await state.clear()


