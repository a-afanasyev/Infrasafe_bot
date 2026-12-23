"""Исполнитель: групповой пул, взятие, закуп/выполнение заявки (ExecutorRequestStates)."""

import asyncio
from aiogram import F
from aiogram.types import Message, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from sqlalchemy.orm import Session
from uk_management_bot.database.models.user import User
from uk_management_bot.services.request_access import can_upload_completion_sync, has_request_access_sync
from uk_management_bot.services.request_handler_service import RequestHandlerService
from uk_management_bot.services.group_pool_notify import notify_group_pool_claimed_sync
from uk_management_bot.integrations import get_media_client
from uk_management_bot.services.request_media_entries import parse_media_entries, send_media_entries

from uk_management_bot.keyboards.base import get_user_contextual_keyboard
from uk_management_bot.utils.fsm_media import BOT_MEDIA_MAX_FILES, append_fsm_media
import logging

# Localization imports - TASK 17 Phase 2
from uk_management_bot.utils.helpers import get_text, get_user_language
# Single Source of Truth for button texts - TASK 17 Entry Handler Fix

from ._router import router

from .shared import (
    _db_scope,
    GROUP_POOL_TEXTS,
)

logger = logging.getLogger(__name__)


# ===== ОБРАБОТЧИКИ НАЗНАЧЕНИЯ ИСПОЛНИТЕЛЕЙ =====

# NOTE: assign_duty_* is handled by handlers/admin.py:handle_assign_duty_executor_admin,
# which commits the group assignment and notifies executors on an active shift.
# A duplicate handler here previously shadowed it (requests_router is registered
# before admin_router) and silently dropped the assignment — see test_bug_duty_assign_routing.


# NOTE: assign_specific_* and assign_executor_* are handled by handlers/admin.py
# (handle_assign_specific_executor_admin / handle_final_executor_assignment_admin), which
# route through AssignmentService — creating a RequestAssignment row, cancelling stale
# assignments, and writing an audit log. Duplicate copies lived here and shadowed them
# (requests_router precedes admin_router); the old copy set request.executor_id directly
# with assignment_type="manual" and skipped the assignment record/audit. See
# test_bug_duty_assign_routing.


# `back_to_assignment_type_*` обрабатывается в handlers/admin.py::
# handle_back_to_assignment_type_admin (функционально идентичная копия). Дубликат
# здесь затенял её (requests_router раньше admin_router). Удалён —
# см. test_bug_duty_assign_routing::test_back_to_assignment_type_owned_by_admin.


# ============================
# ОБРАБОТЧИКИ ИСПОЛНИТЕЛЯ
# ============================

class ExecutorRequestStates(StatesGroup):
    """Состояния для работы исполнителя с заявками"""
    waiting_purchase_comment = State()  # Ожидание комментария для закупа
    waiting_completion_comment = State()  # Ожидание комментария для завершения
    waiting_completion_media = State()  # Ожидание медиа для завершения


@router.callback_query(F.data.startswith("executor_view_media_"))
async def executor_view_media(callback: CallbackQuery, *, _db=None):
    """Просмотр медиа-файлов заявки исполнителем"""
    answered = False
    try:
        request_number = callback.data.replace("executor_view_media_", "")
        with _db_scope(_db) as db_session:
            service = RequestHandlerService(db_session)
            lang = get_user_language(callback.from_user.id, db_session)

            request = service.get_request_by_number(request_number)

            if not request:
                await callback.answer(get_text("requests.request_not_found", language=lang), show_alert=True)
                return

            # Права — канон `services/request_access` (как listing.py). Номер заявки
            # приходит из callback_data (перебираемый формат) — без проверки хендлер
            # отдавал медиа ЛЮБОЙ заявки. Отказ — ТЕМ ЖЕ текстом, что «не найдено»:
            # иначе разница ответов — оракул существования заявки.
            requester = service.get_user_by_telegram_id(callback.from_user.id)
            if not requester or not has_request_access_sync(db_session, requester, request):
                await callback.answer(get_text("requests.request_not_found", language=lang), show_alert=True)
                return

            request_media_files = request.media_files

        # Отправка — services/request_media_entries.py: три формы элементов
        # (в т.ч. файлы медиа-сервиса байтами), чанки по лимиту Telegram.
        entries = parse_media_entries(request_media_files)
        if not entries:
            await callback.answer(get_text("requests.no_media_files", language=lang), show_alert=True)
            return

        # A9-P3-15: callback отвечаем ДО скачивания/отправки — файлы медиа-сервиса
        # тянутся байтами последовательно, и поздний answer ловил «query is too old».
        await callback.answer()
        answered = True
        sent = await send_media_entries(callback.message, entries, get_media_client())
        if not sent:
            await callback.message.answer(get_text("requests.no_media_files", language=lang))

    except Exception as e:
        logger.error(f"Ошибка просмотра медиа исполнителем: {e}")
        lang = "ru"            # ARCH-013: не открываем вторую сессию на error-path
        if answered:
            await callback.message.answer(get_text("common.error", language=lang))
        else:
            await callback.answer(get_text("common.error", language=lang), show_alert=True)


async def _photo_facts_or_error(request_number: str, action, payload: dict):
    """Факты правила фото для sync-раннера: (facts, None) либо (None, ключ локали).

    Правило выключено → (None, None). Сеть — здесь, до транзакции раннера."""
    from uk_management_bot.services.photo_rules import photo_facts_for
    from uk_management_bot.utils.request_workflow import (
        ActionCommand, PhotoFactsUnavailable)
    try:
        return await photo_facts_for(
            ActionCommand("photo-facts", action, payload), request_number), None
    except PhotoFactsUnavailable:
        return None, "requests.photos_check_unavailable"


def _run_executor_command(request_number: str, user_id, action, payload: dict,
                          command_id: str, *, photos=None):
    """PR2a-5: исполнительский переход через единый layer (canonical-write).

    run_command сам грузит под FOR UPDATE, авторизует (assigned + активная
    смена), пишет patch+audit+outbox в одной tx. Возвращает (outcome, error_key):
    error_key=None при успехе, иначе ключ локали для ответа пользователю.
    """
    from uk_management_bot.database.session import SessionLocal
    from uk_management_bot.services.workflow_runner import (
        run_command_sync, RequestNotFound)
    from uk_management_bot.utils.request_workflow import (
        ActionCommand, PrincipalRef,
        NotAuthorized, InvalidTransition, RepeatRejected, RepeatConflict,
        PhotoFactsUnavailable, PhotosRequired, WorkflowError)
    from uk_management_bot.services.request_materials.close import MaterialsNotPosted
    try:
        outcome = run_command_sync(
            SessionLocal, request_number,
            PrincipalRef(kind="user", user_id=user_id, source="telegram"),
            ActionCommand(command_id, action, payload),
            photos=photos,
        )
        return outcome, None
    except RequestNotFound:
        return None, "requests.request_not_found"
    except NotAuthorized:
        return None, "requests.executor_not_authorized"
    except PhotosRequired:
        return None, "requests.photos_required"
    except PhotoFactsUnavailable:
        return None, "requests.photos_check_unavailable"
    except MaterialsNotPosted:
        # Черновик материалов проводит только «Готово» с фото (бот-кнопка или TWA).
        return None, "requests.materials_not_posted"
    except (InvalidTransition, RepeatRejected, RepeatConflict):
        return None, "requests.executor_status_conflict"
    except WorkflowError:
        return None, "common.error"


def _build_group_pool_view(db_session: Session, user: User, lang: str):
    """FEAT-группы: построить (text, keyboard|None) пула «свободных» group-заявок
    с кнопкой «🙋 Взять #N» по каждой. Пустой пул → текст без клавиатуры."""
    from uk_management_bot.keyboards.requests import (
        resolve_category_key, get_category_display)
    from uk_management_bot.utils.address_helpers import localize_address
    import html as _html

    pool = RequestHandlerService(db_session).list_group_pool(user)
    title = get_text("requests.group_pool_title", language=lang) or "🆓 Свободные заявки"
    if not pool:
        empty = get_text("requests.group_pool_empty", language=lang) or "Свободных заявок нет"
        return f"{title}\n\n{empty}", None

    claim_text = get_text("requests.executor_claim_button", language=lang) or "🙋 Взять в работу"
    address_label = get_text("requests.address_label", language=lang) or "Адрес"
    lines = [title, ""]
    rows: list = []
    for i, r in enumerate(pool, 1):
        category_display = get_category_display(resolve_category_key(r.category), language=lang)
        lines.append(f"{i}. 🔧 #{r.request_number} — {category_display}")
        # A9-P2-2: адрес — пользовательский текст в HTML-сообщении.
        lines.append(f"   {address_label} {_html.escape(localize_address(r.address, lang))}")
        lines.append("")
        rows.append([InlineKeyboardButton(
            text=f"{claim_text} #{r.request_number}",
            callback_data=f"claim_request_{r.request_number}")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


async def _render_group_pool(message: Message, db_session: Session,
                             user: User, lang: str) -> None:
    """edit-вариант (перерисовка после взятия / открытия из inline)."""
    text, kb = _build_group_pool_view(db_session, user, lang)
    try:
        await message.edit_text(text, reply_markup=kb)
    except TelegramBadRequest:
        pass


@router.message(F.text.in_(GROUP_POOL_TEXTS))
async def show_group_pool_message(message: Message, state: FSMContext):
    """FEAT-группы: реплай-кнопка «🆓 Свободные заявки» (исполнитель) → пул."""
    try:
        with _db_scope(None) as db_session:
            lang = get_user_language(message.from_user.id, db_session)
            user = RequestHandlerService(db_session).get_user_by_telegram_id(
                message.from_user.id)
            if not user:
                await message.answer(get_text("common.user_not_found", language=lang))
                return
            text, kb = _build_group_pool_view(db_session, user, lang)
            await message.answer(text, reply_markup=kb)
    except Exception as e:
        logger.error(f"Ошибка показа пула (реплай): {e}")
        await message.answer(get_text("common.error", language="ru"))


@router.callback_query(F.data == "group_pool")
async def show_group_pool(callback: CallbackQuery, state: FSMContext):
    """FEAT-группы: открыть пул «свободных» group-заявок (только дежурным)."""
    try:
        with _db_scope(None) as db_session:
            lang = get_user_language(callback.from_user.id, db_session)
            user = RequestHandlerService(db_session).get_user_by_telegram_id(
                callback.from_user.id)
            if not user:
                await callback.answer(get_text("common.user_not_found", language=lang), show_alert=True)
                return
            await _render_group_pool(callback.message, db_session, user, lang)
            await callback.answer()
    except Exception as e:
        logger.error(f"Ошибка показа пула свободных заявок: {e}")
        await callback.answer(get_text("common.error", language="ru"), show_alert=True)


@router.callback_query(F.data.startswith("claim_request_"))
async def claim_group_request(callback: CallbackQuery, state: FSMContext):
    """FEAT-группы: исполнитель «берёт» group-заявку из пула (EXECUTOR_CLAIM).

    Успех → группа конвертируется в individual на взявшего; заявка уходит из
    пула, у взявшего появляются рабочие действия. NotAuthorized → «уже взято».
    """
    from uk_management_bot.utils.request_workflow import Action
    try:
        request_number = callback.data.replace("claim_request_", "")
        with _db_scope(None) as db_session:
            lang = get_user_language(callback.from_user.id, db_session)
            user = RequestHandlerService(db_session).get_user_by_telegram_id(
                callback.from_user.id)
            if not user:
                await callback.answer(get_text("common.user_not_found", language=lang), show_alert=True)
                return
            _outcome, error_key = await asyncio.to_thread(
                _run_executor_command,
                request_number, user.id, Action.EXECUTOR_CLAIM, {}, callback.id)
            if error_key is not None:
                # В контексте взятия NotAuthorized/конфликт = заявку уже взяли.
                if error_key in ("requests.executor_not_authorized",
                                 "requests.executor_status_conflict"):
                    msg = get_text("requests.request_already_claimed", language=lang) \
                        or "Заявку уже взяли"
                else:
                    msg = get_text(error_key, language=lang)
                await callback.answer(msg, show_alert=True)
                # пул мог измениться — перерисовать
                await _render_group_pool(callback.message, db_session, user, lang)
                return
            await callback.answer(
                get_text("requests.request_claimed_success", language=lang)
                or "Вы взяли заявку в работу", show_alert=True)
            await notify_group_pool_claimed_sync(db_session, request_number, user)
            await _render_group_pool(callback.message, db_session, user, lang)
    except Exception as e:
        logger.error(f"Ошибка взятия заявки из пула: {e}")
        await callback.answer(get_text("common.error", language="ru"), show_alert=True)


def _cancel_input_keyboard(request_number: str, lang: str) -> InlineKeyboardMarkup:
    """«Отмена» ввода: возвращает в карточку заявки (она снимает состояние)."""
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
        text=get_text("common.cancel", language=lang), callback_data=f"view_request_{request_number}")]])


@router.callback_query(F.data.startswith("executor_purchase_"))
async def executor_request_purchase(callback: CallbackQuery, state: FSMContext):
    """Исполнитель переводит заявку в 'Закуп'"""
    try:
        request_number = callback.data.replace("executor_purchase_", "")
        with _db_scope(None) as db_session:
            lang = get_user_language(callback.from_user.id, db_session)

        await state.update_data(executor_request_number=request_number)
        await state.set_state(ExecutorRequestStates.waiting_purchase_comment)

        await callback.message.edit_text(
            get_text("requests.executor_purchase_prompt", language=lang).format(request_number=request_number),
            parse_mode="HTML",
            reply_markup=_cancel_input_keyboard(request_number, lang),
        )
        await callback.answer()

    except Exception as e:
        logger.error(f"Ошибка начала процесса закупа: {e}")
        lang = "ru"            # ARCH-013: не открываем вторую сессию на error-path
        await callback.answer(get_text("common.error", language=lang), show_alert=True)


@router.message(ExecutorRequestStates.waiting_purchase_comment)
async def executor_process_purchase_comment(message: Message, state: FSMContext):
    """Обработка комментария для закупа"""
    try:
        data = await state.get_data()
        request_number = data.get("executor_request_number")

        with _db_scope(None) as db_session:
            service = RequestHandlerService(db_session)
            lang = get_user_language(message.from_user.id, db_session)

            request = service.get_request_by_number(request_number)

            if not request:
                await message.answer(get_text("requests.request_not_found", language=lang))
                await state.clear()
                return

            # Канонический переход (PR2a-5): EXECUTOR_PURCHASE (В работе→Закуп)
            # через единый layer. Комментарий исполнителя → requested_materials
            # (канон-поле). Активную смену + назначение проверяет run_command.
            from uk_management_bot.utils.request_workflow import Action
            actor = service.get_user_by_telegram_id(message.from_user.id)
            outcome, err = await asyncio.to_thread(
                _run_executor_command,
                request_number, actor.id if actor else None,
                Action.EXECUTOR_PURCHASE, {"requested_materials": message.text},
                command_id=f"exec-purchase-{request_number}-{message.message_id}",
            )
            if err:
                await message.answer(get_text(err, language=lang))
                await state.clear()
                return

            # Best-effort post-commit: уведомление + ответ. run_command коммитит в
            # отдельной сессии → expire_all сбрасывает identity-map middleware-сессии,
            # иначе повторный query вернёт устаревший объект (не свежий).
            service.expire_all()
            request = service.get_request_by_number(request_number)
            # AUD6-P1-6: адресно — матрицей интентов (общей с API), в канал — хелпером.
            from uk_management_bot.services.workflow_notifications import (
                dispatch_notify_intents_sync, notify_channel_status_changed,
            )
            await dispatch_notify_intents_sync(
                db_session, request_number, outcome.post_commit_intents, bot=message.bot)
            await notify_channel_status_changed(
                message.bot, request, outcome.old_status, outcome.public_status)

        await message.answer(
            get_text("requests.purchase_comment_saved", language=lang).format(request_number=request_number),
            reply_markup=await get_user_contextual_keyboard(message.from_user.id)
        )

        await state.clear()

    except Exception as e:
        logger.error(f"Ошибка обработки комментария закупа: {e}")
        lang = "ru"            # ARCH-013: не открываем вторую сессию на error-path
        await message.answer(get_text("common.error", language=lang))
        await state.clear()


@router.callback_query(F.data.startswith("executor_complete_"))
async def executor_complete_request(callback: CallbackQuery, state: FSMContext):
    """Исполнитель переводит заявку в 'Выполнено'"""
    try:
        request_number = callback.data.replace("executor_complete_", "")
        with _db_scope(None) as db_session:
            lang = get_user_language(callback.from_user.id, db_session)

        await state.update_data(executor_request_number=request_number, completion_media=[])
        await state.set_state(ExecutorRequestStates.waiting_completion_comment)

        await callback.message.edit_text(
            get_text("requests.executor_complete_prompt", language=lang).format(request_number=request_number),
            parse_mode="HTML",
            reply_markup=_cancel_input_keyboard(request_number, lang),
        )
        await callback.answer()

    except Exception as e:
        logger.error(f"Ошибка начала завершения заявки: {e}")
        lang = "ru"            # ARCH-013: не открываем вторую сессию на error-path
        await callback.answer(get_text("common.error", language=lang), show_alert=True)


@router.message(ExecutorRequestStates.waiting_completion_comment)
async def executor_process_completion_comment(message: Message, state: FSMContext):
    """Обработка комментария для завершения"""
    try:
        data = await state.get_data()
        request_number = data.get("executor_request_number")

        with _db_scope(None) as db_session:
            lang = get_user_language(message.from_user.id, db_session)

        await state.update_data(completion_comment=message.text)
        await state.set_state(ExecutorRequestStates.waiting_completion_media)

        # Создаем клавиатуру
        keyboard = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=get_text("requests.finish_without_media", language=lang), callback_data=f"executor_finish_completion_{request_number}")],
            [InlineKeyboardButton(text=get_text("common.cancel", language=lang), callback_data=f"view_request_{request_number}")]
        ])

        await message.answer(
            get_text("requests.send_completion_media_prompt", language=lang),
            reply_markup=keyboard
        )

    except Exception as e:
        logger.error(f"Ошибка обработки комментария завершения: {e}")
        lang = "ru"            # ARCH-013: не открываем вторую сессию на error-path
        await message.answer(get_text("common.error", language=lang))
        await state.clear()


@router.message(ExecutorRequestStates.waiting_completion_media, F.video | F.document | F.video_note)
async def executor_reject_completion_non_photo(message: Message, language: str = "ru", **_kwargs):
    """Фотоотчёт — только фото (решение владельца 2026-12-12): видео и файлы не берём.
    Язык — из LocalizationMiddleware: без похода в БД (ратчет AUD3-07)."""
    await message.answer(get_text("requests.completion_photo_only", language=language))


@router.message(ExecutorRequestStates.waiting_completion_media, F.photo)
async def executor_collect_completion_media(message: Message, state: FSMContext):
    """Сбор фото для завершения заявки"""
    try:
        data = await state.get_data()
        request_number = data.get("executor_request_number")

        with _db_scope(None) as db_session:
            lang = get_user_language(message.from_user.id, db_session)

        item = {"type": "photo", "file_id": message.photo[-1].file_id}

        # A9-P1-1: атомарная дозапись — части альбома приходят конкурентно;
        # A9-P3-15: лимит тот же, что у создания заявки (раньше его не было).
        result = await append_fsm_media(
            state, "completion_media", item, media_group_id=message.media_group_id,
            message_id=message.message_id
        )
        if not result.added:
            if result.notify:
                await message.answer(
                    get_text("requests.media_limit_reached", language=lang, max=BOT_MEDIA_MAX_FILES)
                )
            return

        # Обновляем клавиатуру с счетчиком
        finish_button_text = get_text("requests.finish_with_files", language=lang).format(count=result.count)
        keyboard = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=finish_button_text, callback_data=f"executor_finish_completion_{request_number}")],
            [InlineKeyboardButton(text=get_text("common.cancel", language=lang), callback_data=f"view_request_{request_number}")]
        ])

        await message.answer(
            get_text("requests.file_added_send_more", language=lang).format(count=result.count),
            reply_markup=keyboard
        )

    except Exception as e:
        logger.error(f"Ошибка сбора медиа для завершения: {e}")
        lang = "ru"            # ARCH-013: не открываем вторую сессию на error-path
        await message.answer(get_text("common.error", language=lang))


@router.callback_query(F.data.startswith("executor_finish_completion_"))
async def executor_finish_completion(callback: CallbackQuery, state: FSMContext):
    """Финализация завершения заявки"""
    try:
        request_number = callback.data.replace("executor_finish_completion_", "")
        data = await state.get_data()
        # Фото и комментарий лежат в FSM, номер — в кнопке. Кнопка под старым сообщением
        # другой заявки закрыла бы её чужими фотографиями: сверяем до загрузки.
        if data.get("executor_request_number") != request_number:
            with _db_scope(None) as db_session:
                lang = get_user_language(callback.from_user.id, db_session)
            await callback.answer(get_text("requests.completion_button_stale", language=lang), show_alert=True)
            return
        completion_comment = data.get("completion_comment", "")
        # Только фото: FSM, начатая до запрета видео/файлов, может их ещё держать.
        completion_media = [m for m in data.get("completion_media", []) if m.get("type", "photo") == "photo"]

        with _db_scope(None) as db_session:
            service = RequestHandlerService(db_session)
            lang = get_user_language(callback.from_user.id, db_session)

            request = service.get_request_by_number(request_number)

            # BOT-01 (ревью 2026-11-07): право — ДО загрузки. Файлы уходят в
            # media-service как completion_* заявки из callback, а фотоотчёт
            # читается оттуда же: без этой проверки любой пользователь бота
            # подкладывал фото в чужую заявку, канон отказывал уже после.
            # Отказ — текстом «не найдено», как в executor_view_media.
            actor = service.get_user_by_telegram_id(callback.from_user.id)
            if not request or actor is None or not can_upload_completion_sync(db_session, actor, request):
                await callback.answer(get_text("requests.request_not_found", language=lang), show_alert=True)
                await state.clear()
                return

            # Загружаем медиа-файлы в Media Service (если есть)
            media_service_files = []
            if completion_media:
                from uk_management_bot.utils.media_helpers import upload_report_file_to_media_service
                bot = callback.bot
                uploaded_by = actor.id

                logger.info(f"Загрузка {len(completion_media)} файлов в Media Service для заявки {request_number}")

                for idx, media_item in enumerate(completion_media, 1):
                    file_id = media_item.get("file_id")

                    try:
                        result = await upload_report_file_to_media_service(
                            bot=bot,
                            file_id=file_id,
                            request_number=request_number,
                            report_type="completion_photo",
                            description=f"Report #{idx}",
                            uploaded_by=uploaded_by
                        )

                        if result:
                            media_service_files.append({
                                "media_id": result["media_file"]["id"],
                                "file_url": result["media_file"]["file_url"],
                                "type": "photo"
                            })
                            logger.info(f"Файл #{idx} загружен в Media Service: media_id={result['media_file']['id']}")
                        else:
                            logger.warning(f"Не удалось загрузить файл #{idx} в Media Service")

                    except Exception as e:
                        logger.error(f"Ошибка загрузки файла #{idx} в Media Service: {e}")

            # Канонический переход (PR2a-5): EXECUTOR_COMPLETE (В работе→Выполнена)
            # через единый layer. Медиа уже загружены в Media Service ВЫШЕ (сетевой
            # I/O — вне транзакции). Отчёт → completion_report, файлы →
            # completion_media (list; ридеры принимают и list, и json-строку).
            from uk_management_bot.utils.request_workflow import Action
            media_payload = media_service_files if media_service_files else completion_media
            complete_payload = {"completion_report": completion_comment or "",
                                "completion_media": media_payload or []}
            photos, err = await _photo_facts_or_error(
                request_number, Action.EXECUTOR_COMPLETE, complete_payload)
            outcome, err = (None, err) if err else await asyncio.to_thread(
                _run_executor_command,
                request_number, actor.id,
                Action.EXECUTOR_COMPLETE, complete_payload,
                command_id=f"exec-complete-{request_number}-{callback.id}",
                photos=photos,
            )
            if err:
                await callback.answer(get_text(err, language=lang), show_alert=True)
                await state.clear()
                return

            # Best-effort post-commit: уведомление. expire_all сбрасывает identity-map
            # middleware-сессии (run_command коммитит в отдельной) → query вернёт свежий объект.
            service.expire_all()
            request = service.get_request_by_number(request_number)
            # AUD6-P1-6: адресно — матрицей интентов (общей с API), в канал — хелпером.
            from uk_management_bot.services.workflow_notifications import (
                dispatch_notify_intents_sync, notify_channel_status_changed,
            )
            await dispatch_notify_intents_sync(
                db_session, request_number, outcome.post_commit_intents, bot=callback.bot)
            await notify_channel_status_changed(
                callback.bot, request, outcome.old_status, outcome.public_status)

            # Формируем сообщение с результатом
            message_text = get_text("requests.request_completed_title", language=lang).format(request_number=request_number)
            import html as _html  # A9-P2-2: комментарий исполнителя в HTML
            message_text += get_text("requests.comment_label", language=lang).format(comment=_html.escape(completion_comment or ""))
            if media_service_files:
                message_text += get_text("requests.files_uploaded_to_media_service", language=lang).format(count=len(media_service_files))
            elif completion_media:
                message_text += get_text("requests.files_saved_locally", language=lang).format(count=len(completion_media))

            await callback.message.edit_text(message_text, parse_mode="HTML")

            await state.clear()
            await callback.answer(get_text("requests.request_completed_short", language=lang))

    except Exception as e:
        logger.error(f"Ошибка финализации завершения: {e}")
        lang = "ru"            # ARCH-013: не открываем вторую сессию на error-path
        await callback.answer(get_text("common.error", language=lang), show_alert=True)
        await state.clear()


@router.callback_query(F.data.startswith("executor_work_"))
async def executor_return_to_work(callback: CallbackQuery):
    """Возврат заявки в работу из статуса Закуп/Уточнение"""
    try:
        request_number = callback.data.replace("executor_work_", "")
        with _db_scope(None) as db_session:
            service = RequestHandlerService(db_session)
            lang = get_user_language(callback.from_user.id, db_session)

            # Канонический переход (PR2a-5): EXECUTOR_RESUME (Закуп/Уточнение→
            # В работе) через единый layer. Исполнителю разрешён self-resume
            # (продуктовое решение 2026-06-10); активную смену+назначение проверяет
            # run_command.
            from uk_management_bot.utils.request_workflow import Action
            actor = service.get_user_by_telegram_id(callback.from_user.id)
            outcome, err = await asyncio.to_thread(
                _run_executor_command,
                request_number, actor.id if actor else None,
                Action.EXECUTOR_RESUME, {},
                command_id=f"exec-resume-{request_number}-{callback.id}",
            )
            if err:
                await callback.answer(get_text(err, language=lang), show_alert=True)
                return

            # Best-effort post-commit: уведомление. expire_all сбрасывает identity-map
            # middleware-сессии (run_command коммитит в отдельной) → query вернёт свежий объект.
            service.expire_all()
            request = service.get_request_by_number(request_number)
            # AUD6-P1-6: адресно — матрицей интентов (общей с API), в канал — хелпером.
            from uk_management_bot.services.workflow_notifications import (
                dispatch_notify_intents_sync, notify_channel_status_changed,
            )
            await dispatch_notify_intents_sync(
                db_session, request_number, outcome.post_commit_intents, bot=callback.bot)
            await notify_channel_status_changed(
                callback.bot, request, outcome.old_status, outcome.public_status)

            await callback.message.edit_text(
                get_text("requests.request_returned_to_work", language=lang).format(request_number=request_number),
                parse_mode="HTML"
            )
            await callback.answer(get_text("requests.request_in_work", language=lang))

    except Exception as e:
        logger.error(f"Ошибка возврата заявки в работу: {e}")
        lang = "ru"            # ARCH-013: не открываем вторую сессию на error-path
        await callback.answer(get_text("common.error", language=lang), show_alert=True)
