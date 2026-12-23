"""Менеджер: смены-кнопка, возврат в работу, редактирование материалов."""
import asyncio
from aiogram import F
from aiogram.types import Message, CallbackQuery
from aiogram.fsm.context import FSMContext
from sqlalchemy.orm import Session

from uk_management_bot.services.admin_handler_service import AdminHandlerService
from uk_management_bot.keyboards.admin import (
    get_manager_main_keyboard,
)
from uk_management_bot.keyboards.base import get_user_contextual_keyboard
from uk_management_bot.utils.constants import (
    REQUEST_STATUS_PURCHASE,
)

import html
import logging
from uk_management_bot.utils.helpers import get_text
from uk_management_bot.database.models.user import User
from uk_management_bot.utils.auth_helpers import has_admin_access
from uk_management_bot.utils.business_time import fmt_datetime
from uk_management_bot.utils.datetime_utils import utc_now
from datetime import datetime, timezone

from ._router import router

from .shared import (
    ADMIN_SHIFTS_TEXTS,
    ManagerStates,
)

logger = logging.getLogger(__name__)


@router.message(F.text.in_(ADMIN_SHIFTS_TEXTS))
async def handle_admin_shifts_button(message: Message, state: FSMContext, db: Session, roles: list = None, active_role: str = None, user: User = None, language: str = "ru"):
    """Обработчик кнопки 'Смены' в админ панели"""
    lang = language
    
    # Проверяем права доступа
    if not has_admin_access(roles=roles, user=user):
        await message.answer(
            get_text("auth.no_access", language=lang),
            reply_markup=await get_user_contextual_keyboard(message.from_user.id)
        )
        return
    
    # Прямой вызов интерфейса управления сменами без декоратора
    try:
        from uk_management_bot.keyboards.shift_management import get_main_shift_menu
        from uk_management_bot.states.shift_management import ShiftManagementStates
        from uk_management_bot.utils.helpers import get_user_language

        language = get_user_language(message.from_user.id, db)

        # Сначала обновляем Reply клавиатуру на главную клавиатуру менеджера
        await message.answer(
            get_text("admin.handlers.shift_management_title", language=lang),
            reply_markup=get_manager_main_keyboard(language=lang),
            parse_mode="HTML"
        )

        # Затем отправляем меню смен с inline кнопками
        await message.answer(
            get_text("admin.handlers.choose_action", language=lang),
            reply_markup=get_main_shift_menu(language),
            parse_mode="HTML"
        )

        await state.set_state(ShiftManagementStates.main_menu)
        
    except Exception as e:
        logger.error(f"Ошибка при открытии управления сменами: {e}")
        await message.answer(
            get_text("admin.handlers.shift_management_unavailable", language=lang),
            parse_mode="HTML",
            reply_markup=get_manager_main_keyboard(language=lang)
        )


def _purchase_history_entry(request, current_date: str, lang: str) -> str:
    """Запись в историю закупов: материалы, комментарий менеджера, дата."""
    comment = request.manager_materials_comment or get_text("admin.handlers.no_comments", language=lang)
    return (
        get_text("admin.handlers.purchase_history_completed_header", language=lang) + "\n"
        + get_text("admin.handlers.purchase_history_materials_label", language=lang).format(materials=request.requested_materials.strip()) + "\n"  # html-raw: пишется в БД, экранируется при показе
        + get_text("admin.handlers.purchase_history_comment_label", language=lang).format(comment=comment) + "\n"  # html-raw: пишется в БД, экранируется при показе
        + get_text("admin.handlers.purchase_history_date_label", language=lang).format(date=current_date)
    )


@router.callback_query(F.data.startswith("purchase_return_to_work_"))
async def handle_return_to_work(callback: CallbackQuery, db: Session, roles: list = None, active_role: str = None, user: User = None, language: str = "ru"):
    """Обработка возврата заявки из закупа в работу"""
    try:
        lang = language
        logger.info(f"Возврат заявки из закупа в работу менеджером {callback.from_user.id}")

        # Проверяем права доступа
        if not has_admin_access(roles=roles, user=user):
            await callback.answer(get_text("admin.handlers.no_access_actions", language=lang), show_alert=True)
            return
        
        request_number = callback.data.replace("purchase_return_to_work_", "")

        svc = AdminHandlerService(db)
        # Получаем заявку
        request = svc.get_request_by_number(request_number)
        if not request:
            await callback.answer(get_text("admin.handlers.request_not_found", language=lang), show_alert=True)
            return

        # Проверяем, что заявка в статусе "Закуп" (UX-предчек; канон ре-валидирует)
        if request.status != REQUEST_STATUS_PURCHASE:
            await callback.answer(get_text("admin.handlers.request_not_in_purchase", language=lang), show_alert=True)
            return

        # PR2c: разделитель «--закуплено DATE--» в requested_materials (workflow-
        # поле канона) вычисляем ЛОКАЛЬНО и передаём в payload; purchase_history
        # (вне workflow-полей) пишем post-commit. Итог-статус Закуп→В работе —
        # канон MANAGER_PURCHASE_DONE.
        final_materials = None
        history_entry = None
        if request.requested_materials:
            current_date = fmt_datetime(utc_now())
            procurement_separator = f"--закуплено {current_date}--"
            final_materials = request.requested_materials + f"\n{procurement_separator}\n"
            history_entry = _purchase_history_entry(request, current_date, lang)

        from uk_management_bot.database.session import SessionLocal
        from uk_management_bot.services.workflow_runner import (
            run_command_sync, RequestNotFound)
        from uk_management_bot.utils.request_workflow import (
            Action, ActionCommand, PrincipalRef, WorkflowError)
        payload = {}
        if final_materials is not None:
            payload["requested_materials"] = final_materials
        try:
            await asyncio.to_thread(
                run_command_sync,
                SessionLocal, request_number,
                PrincipalRef(kind="user", user_id=user.id, source="telegram"),
                ActionCommand(callback.id, Action.MANAGER_PURCHASE_DONE, payload),
            )
        except RequestNotFound:
            await callback.answer(get_text("admin.handlers.request_not_found", language=lang), show_alert=True)
            return
        except WorkflowError as e:
            logger.info(f"MANAGER_PURCHASE_DONE отклонён для {request_number}: {e}")
            await callback.answer(get_text("admin.handlers.error_occurred", language=lang), show_alert=True)
            return

        # Post-commit: purchase_history (вне workflow-полей). run_command писал
        # в своей сессии → перечитываем свежей.
        svc.expire_all()
        request = svc.get_request_by_number(request_number)
        if request is not None and history_entry is not None:
            svc.append_purchase_history(request, history_entry)

        await callback.answer(get_text("admin.handlers.request_returned_to_work_short", language=lang))

        # Загружаем обновленный список заявок в закупе
        requests = svc.list_purchase_requests(limit=10)

        # A9-P2-33: edit_text — только inline-markup; без него кнопки карточки снимаются (меню уже на экране).
        if not requests:
            await callback.message.edit_text(get_text("admin.handlers.no_procurement_requests", language=lang))
            return

        # Показываем обновленный список заявок в закупе
        text = get_text("admin.handlers.procurement_updated_list", language=lang) + "\n\n"
        for i, r in enumerate(requests, 1):
            # A9-P2-2: адрес/категория — пользовательский текст в HTML.
            addr = html.escape(r.address[:40]) + ("…" if len(r.address) > 40 else "")
            text += f"{i}. #{r.request_number} - {html.escape(r.category or '')}\n"
            text += f"   📍 {addr}\n\n"
        
        await callback.message.edit_text(text)
        
        logger.info(f"Заявка {request_number} возвращена в работу менеджером {callback.from_user.id}")
        
    except Exception as e:
        logger.error(f"Ошибка возврата заявки из закупа в работу: {e}")
        await callback.answer(get_text("admin.handlers.error_occurred", language=lang), show_alert=True)


@router.callback_query(F.data.startswith("edit_materials_"))
async def handle_edit_materials(callback: CallbackQuery, state: FSMContext, db: Session, roles: list = None, active_role: str = None, user: User = None, language: str = "ru"):
    """Обработка редактирования списка материалов для закупа"""
    try:
        lang = language
        logger.info(f"Редактирование списка материалов менеджером {callback.from_user.id}")

        # Проверяем права доступа
        if not has_admin_access(roles=roles, user=user):
            await callback.answer(get_text("admin.handlers.no_access_actions", language=lang), show_alert=True)
            return
        
        request_number = callback.data.replace("edit_materials_", "")

        # Получаем заявку
        request = AdminHandlerService(db).get_request_by_number(request_number)
        if not request:
            await callback.answer(get_text("admin.handlers.request_not_found", language=lang), show_alert=True)
            return

        # Проверяем, что заявка в статусе "Закуп"
        if request.status != REQUEST_STATUS_PURCHASE:
            await callback.answer(get_text("admin.handlers.request_not_in_purchase", language=lang), show_alert=True)
            return

        # Сохраняем номер заявки в состоянии
        await state.update_data(edit_materials_request_number=request_number)
        await state.set_state(ManagerStates.waiting_for_materials_edit)

        # Показываем запрошенные материалы от исполнителя и текущий комментарий менеджера
        requested = request.requested_materials or get_text("admin.handlers.not_specified", language=lang)
        manager_comment = request.manager_materials_comment or ""

        text = get_text("admin.handlers.edit_materials_prompt", language=lang).format(
            request_number=request_number,
            requested=html.escape(requested)
        )

        if manager_comment:
            text += get_text("admin.handlers.edit_materials_current_comment", language=lang).format(comment=html.escape(manager_comment)) + "\n\n"

        text += get_text("admin.handlers.edit_materials_enter", language=lang)
        
        await callback.message.answer(text)
        
        await callback.answer()
        
        logger.info(f"Начато редактирование материалов для заявки {request_number} менеджером {callback.from_user.id}")
        
    except Exception as e:
        logger.error(f"Ошибка редактирования списка материалов: {e}")
        await callback.answer(get_text("admin.handlers.error_occurred", language=lang), show_alert=True)


@router.message(ManagerStates.waiting_for_materials_edit)
async def handle_materials_edit_text(message: Message, state: FSMContext, db: Session, roles: list = None, active_role: str = None, user: User = None, language: str = "ru"):
    """Обработка нового текста списка материалов"""
    try:
        lang = language

        # Проверяем права доступа
        if not has_admin_access(roles=roles, user=user):
            await message.answer(get_text("admin.handlers.no_access_actions", language=lang))
            await state.clear()
            return

        data = await state.get_data()
        request_number = data.get("edit_materials_request_number")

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

        # Обновляем комментарий менеджера к материалам (запрошенные материалы НЕ изменяем)
        old_comment = request.manager_materials_comment
        new_comment = message.text.strip()

        # Обновляем историю закупов для сохранения данных
        requested_materials = request.requested_materials or get_text("admin.handlers.not_specified", language=lang)
        purchase_history_entry = (
            get_text("admin.handlers.purchase_history_entry_materials", language=lang).format(materials=requested_materials) + "\n"  # html-raw: пишется в БД, экранируется при показе
            + get_text("admin.handlers.purchase_history_entry_comment", language=lang).format(comment=new_comment) + "\n"  # html-raw: пишется в БД, экранируется при показе
            + get_text("admin.handlers.purchase_history_entry_updated", language=lang).format(date=fmt_datetime(utc_now()))
        )

        svc.update_materials_comment(
            request, new_comment, purchase_history_entry, datetime.now(timezone.utc)
        )

        await message.answer(get_text("admin.handlers.materials_comment_updated", language=lang).format(request_number=request_number), reply_markup=get_manager_main_keyboard(language=lang))
        
        # Добавляем комментарий об изменении
        if user:
            try:
                from uk_management_bot.services.comment_service import CommentService
                comment_service = CommentService(db)
                comment_text = get_text("admin.handlers.comment_changed_text", language=lang).format(
                    old_comment=old_comment or get_text("admin.handlers.comment_absent", language=lang),  # html-raw: пишется в БД, экранируется при показе
                    new_comment=new_comment  # html-raw: пишется в БД, экранируется при показе
                )
                # BUG-159: здесь стояли три чужих keyword'а — request_id=,
                # old_status=, comment= при сигнатуре
                # add_status_change_comment(request_number, user_id,
                # previous_status, new_status, additional_comment). Вызов падал
                # TypeError, который гасил except ниже, и изменение комментария
                # к материалам не попадало в историю заявки никогда.
                _, notices = comment_service.add_status_change_comment(
                    request_number=request_number,
                    user_id=user.id,
                    previous_status=REQUEST_STATUS_PURCHASE,
                    new_status=REQUEST_STATUS_PURCHASE,
                    additional_comment=comment_text
                )

                # Доставка — на языке КАЖДОГО получателя (BUG-174). Хендлер
                # не конвертирован на run_db (middleware-db), поэтому шлём
                # прямо здесь, best-effort как и запись самого комментария.
                from uk_management_bot.services.notification_service import send_to_user

                for notice in notices:
                    try:
                        await send_to_user(message.bot, notice.telegram_id, notice.text)
                    except Exception as notify_error:
                        logger.warning(
                            f"Уведомление о комментарии не доставлено tg={notice.telegram_id}: {notify_error}"
                        )
            except Exception as e:
                logger.error(f"Ошибка добавления комментария: {e}")
                # Не критично, продолжаем
        
        await state.clear()

        logger.info(f"Список материалов для заявки {request_number} обновлен менеджером {message.from_user.id}")

    except Exception as e:
        logger.error(f"Ошибка обновления списка материалов: {e}")
        await message.answer(get_text("admin.handlers.error_updating_materials", language=lang))
        await state.clear()


