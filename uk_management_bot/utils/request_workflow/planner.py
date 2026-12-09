"""Планировщик переходов: патчи/domain-ops/события, plan_transition,
check_repeat, resolve_command, validate_edits.

Block-move из utils/request_workflow.py (AUD5-ARCH-3 волна 10), тела
байт-в-байт.
"""

from __future__ import annotations

from datetime import datetime
from typing import Mapping, Optional

from uk_management_bot.utils.constants import (
    ACCEPTANCE_MODE_MANAGER,
    AUDIT_ACTION_REQUEST_CATEGORY_CHANGED,
    COMMENT_TYPE_CATEGORY_CHANGE,
    REQUEST_STATUS_APPROVED,
    REQUEST_STATUS_CLARIFICATION,
    REQUEST_STATUS_COMPLETED,
    REQUEST_STATUS_EXECUTED,
    REQUEST_STATUS_IN_PROGRESS,
    REQUEST_STATUS_NEW,
)

from .payloads import PAYLOAD_SCHEMAS
from .projections import normalize_status, project_public_status
from .guards import _executor_can_work, _is_assigned_executor, missing_photo_groups
from .specs import ACTION_TABLE, allowed_actions
from .types import (
    STATUS_RETURNED,
    Action,
    ActionCommand,
    ActorContext,
    AddressNotBound,
    DomainOp,
    EditForbidden,
    EventIntent,
    InvalidTransition,
    LegacyStatusIntent,
    NoActiveShift,
    NotAuthorized,
    Op,
    PayloadInvalid,
    PhotosRequired,
    PrincipalRef,
    RepeatConflict,
    RepeatPolicy,
    RepeatRejected,
    RequestState,
    SameExecutor,
    TransitionResult,
    WorkflowSnapshot,
    is_terminal,
)

# ---------------------------------------------------------------------------
# Патчи per-action. После cutover (PR3+4) канон пишется в БД НАПРЯМУЮ:
# «Возвращена» хранится как «Возвращена» (раньше — Исполнено+is_returned=True).
# _storage_status стала identity; backfill (миграция 019) уже привёл legacy-
# строки к канону, dual-read оставлен в normalize_status как страховка.
# ---------------------------------------------------------------------------

def _storage_status(canon: str) -> str:
    """Канон-статус → статус в хранилище. После contract (PR4) — identity."""
    return canon


def _build_patch(action: Action, to_canon: str, actor: ActorContext,
                 payload: Mapping[str, object]) -> tuple[tuple[str, Op, object], ...]:
    ops: list[tuple[str, Op, object]] = [
        ("status", Op.SET, _storage_status(to_canon)),
    ]
    if action in (Action.SYSTEM_DISPATCH_ASSIGN, Action.MANAGER_ASSIGN, Action.ADMIN_RESTORE,
                  Action.SYSTEM_REASSIGN, Action.ASSIGN_GROUP):
        # Ветки взаимоисключающие по построению: у ASSIGN_GROUP в схеме только
        # `group`, у двух других — только `executor_id`, всё остальное схема
        # отвергает как unexpected field. Ветки СИММЕТРИЧНЫ — каждая чистит
        # legacy-поля противоположного типа, чтобы переназначение
        # individual↔group не оставляло stale executor_id/assigned_group.
        has_executor = payload.get("executor_id") is not None
        has_group = payload.get("group") is not None
        if has_executor:
            ops += [("executor_id", Op.SET, payload["executor_id"]),
                    ("assignment_type", Op.SET, "individual"),
                    ("assigned_group", Op.CLEAR, None)]
        if has_group:
            ops += [("assigned_group", Op.SET, payload["group"]),
                    ("assignment_type", Op.SET, "group"),
                    ("executor_id", Op.CLEAR, None)]
        if has_executor or has_group:
            ops += [("assigned_at", Op.SET_NOW, None)]
            if actor.kind == "user":
                ops += [("assigned_by", Op.SET_ACTOR, None)]
    elif action == Action.EXECUTOR_CLAIM:
        # Взятие из пула: group-назначение → individual на взявшего. Снимаем
        # legacy Request.assigned_group (история исходной группы остаётся в
        # RequestAssignment.group_specialization). status уже «В работе».
        ops += [("executor_id", Op.SET_ACTOR, None),
                ("assignment_type", Op.SET, "individual"),
                ("assigned_at", Op.SET_NOW, None),
                ("assigned_group", Op.CLEAR, None)]
    elif action == Action.SYSTEM_AUTO_PROMOTE:
        # Авто-менеджер повышает group→individual на выбранного исполнителя.
        # Op.SET (не Op.SET_ACTOR!): actor.user_id is None для system-актора —
        # SET_ACTOR записал бы NULL. executor_id — конкретный человек из
        # payload планировщика. group_specialization в RequestAssignment НЕ
        # трогаем (история), как и claim_group_assignment.
        ops += [("executor_id", Op.SET, payload["executor_id"]),
                ("assignment_type", Op.SET, "individual"),
                ("assigned_group", Op.CLEAR, None),
                ("assigned_at", Op.SET_NOW, None)]
    elif action == Action.EXECUTOR_PURCHASE:
        ops += [("requested_materials", Op.SET, payload["requested_materials"])]
    elif action == Action.MANAGER_PURCHASE:
        if payload.get("requested_materials") is not None:
            ops += [("requested_materials", Op.SET, payload["requested_materials"])]
    elif action == Action.MANAGER_PURCHASE_DONE:
        if payload.get("manager_materials_comment") is not None:
            ops += [("manager_materials_comment", Op.SET,
                     payload["manager_materials_comment"])]
        if payload.get("requested_materials") is not None:
            ops += [("requested_materials", Op.SET, payload["requested_materials"])]
    elif action in (Action.EXECUTOR_COMPLETE, Action.MANAGER_COMPLETE):
        if payload.get("completion_report") is not None:
            ops += [("completion_report", Op.SET, payload["completion_report"])]
        if payload.get("completion_media") is not None:
            ops += [("completion_media", Op.SET, payload["completion_media"])]
        # «Решено без выезда» (И4): причина — пометка для отчётов; обычное
        # выполнение её снимает (повтор после возврата уже с выездом).
        no_visit = payload.get("no_visit_reason")
        ops += [("no_visit_reason", Op.SET, no_visit.strip())
                if isinstance(no_visit, str) else ("no_visit_reason", Op.CLEAR, None)]
        # Повтор после возврата: пользовательский цикл очищает флаг возврата
        ops += [("is_returned", Op.SET, False),
                # момент сдачи работы — для аналитики; повтор перезаписывает
                ("executed_at", Op.SET_NOW, None)]
    elif action == Action.CLARIFY_REQUEST:
        # текст уточнения дописывается в notes (форматирование — на адаптере)
        if payload.get("notes") is not None:
            ops += [("notes", Op.APPEND, payload["notes"])]
    elif action == Action.MANAGER_CONFIRM:
        ops += [("manager_confirmed", Op.SET, True),
                ("manager_confirmed_by", Op.SET_ACTOR, None),
                ("manager_confirmed_at", Op.SET_NOW, None),
                ("is_returned", Op.SET, False)]
        if to_canon == REQUEST_STATUS_APPROVED:
            # Менеджерская приёмка: подтверждение терминально («Принято») —
            # фиксируем момент завершения, как APPLICANT_ACCEPT/FORCE_ACCEPT.
            ops += [("completed_at", Op.SET_NOW, None)]
        if payload.get("confirmation_notes") is not None:
            ops += [("manager_confirmation_notes", Op.SET,
                     payload["confirmation_notes"])]
    elif action == Action.MANAGER_RETURN_TO_WORK:
        # Причина пишется в СВОЮ колонку: notes затирается обычным менеджерским
        # PATCH и уже занят уточнением/отменой, а `return_reason` принадлежит
        # жителю — это контекст, на который менеджер и отвечает.
        ops += [("is_returned", Op.SET, False),
                ("manager_confirmed", Op.SET, False),
                ("manager_return_reason", Op.SET, payload["reason"].strip())]
    elif action == Action.APPLICANT_ACCEPT:
        ops += [("completed_at", Op.SET_NOW, None)]
    elif action == Action.APPLICANT_RETURN:
        ops += [("is_returned", Op.SET, True),
                ("return_reason", Op.SET, payload["return_reason"]),
                ("return_media", Op.SET, payload.get("return_media") or []),
                ("returned_at", Op.SET_NOW, None),
                ("returned_by", Op.SET_ACTOR, None),
                ("manager_confirmed", Op.SET, False)]
    elif action == Action.MANAGER_FORCE_ACCEPT:
        ops += [("completed_at", Op.SET_NOW, None),
                ("is_returned", Op.SET, False)]
        # «принято за заявителя»: комментарий менеджера дописывается в историю
        # подтверждения (форматирование — на стороне адаптера).
        if payload.get("confirmation_notes") is not None:
            ops += [("manager_confirmation_notes", Op.APPEND,
                     payload["confirmation_notes"])]
    elif action == Action.CANCEL:
        # причина отмены дописывается в notes (форматирование — на адаптере)
        if payload.get("notes") is not None:
            ops += [("notes", Op.APPEND, payload["notes"])]
    return tuple(ops)


def _build_domain_ops(action: Action, snap: WorkflowSnapshot,
                      payload: Mapping[str, object]) -> tuple[DomainOp, ...]:
    if action == Action.APPLICANT_ACCEPT:
        return (DomainOp("create_rating", {"rating": payload["rating"]}),)
    if action == Action.CANCEL:
        return (DomainOp("cancel_active_assignments"),)
    if action == Action.EXECUTOR_CLAIM:
        return (DomainOp("claim_group_assignment"),)
    if action == Action.SYSTEM_AUTO_PROMOTE:
        return (DomainOp("promote_group_assignment",
                         {"executor_id": payload["executor_id"]}),)
    if action in (Action.SYSTEM_DISPATCH_ASSIGN, Action.MANAGER_ASSIGN, Action.ADMIN_RESTORE,
                  Action.SYSTEM_REASSIGN, Action.ASSIGN_GROUP):
        # PR2c: строку RequestAssignment создаём только при фактическом
        # назначении исполнителя/группы (см. _build_patch). FEAT-группы:
        # переназначение из «В работе» безопасно для partial-unique —
        # create_assignment в раннере сам отменяет прошлое active-назначение
        # перед вставкой нового (workflow_runner._apply_domain_op_*), поэтому
        # отдельный cancel здесь не нужен (инвариант «1 active» — за раннером).
        if payload.get("executor_id") is not None or payload.get("group") is not None:
            return (DomainOp("create_assignment", dict(payload)),)
        return ()
    if action in (Action.EXECUTOR_COMPLETE, Action.MANAGER_COMPLETE):
        # Черновик материалов закрывается вместе со сменой статуса: проведённое
        # списание применяется, «нет в справочнике» уходит в разбор, а
        # непроведённый материал из справочника — отказ (design 2.1).
        return (DomainOp("close_material_draft", {"posting_id": payload.get("posting_id"),
                                                  "no_visit": payload.get("no_visit_reason") is not None}),)
    return ()


# Ключи payload, допустимые в audit (PII-гигиена): структурные значения +
# короткие причины. `question` (текст уточнения менеджера) — НАМЕРЕННО включён:
# это вопрос самого менеджера, аудит-след «что спросили» легитимен, а таблица
# audit_logs доступна только привилегированным ролям. Свободный текст/медиа
# заявителя/исполнителя (completion_report, notes, return_reason/_media,
# confirmation_notes) сюда НЕ попадают.
_SAFE_PAYLOAD_KEYS = frozenset({
    "rating", "executor_id", "group", "reason", "question", "category",
})


def _safe_payload(payload: Mapping[str, object]) -> dict:
    """Payload для audit без свободного текста/медиа (PII-гигиена)."""
    return {k: v for k, v in payload.items() if k in _SAFE_PAYLOAD_KEYS}


def _next_return_count(action: Action, snap: WorkflowSnapshot) -> Optional[int]:
    """Новый `return_count`, если переход начинает НОВЫЙ цикл возврата, иначе None.

    Один цикл — одно +1: житель вернул (APPLICANT_RETURN) или менеджер вернул
    сданную работу («Выполнена»/«Исполнено»). Возврат в работу из «Возвращена»
    — продолжение того же цикла (житель уже вернул), счётчик не трогает.
    """
    if action is Action.APPLICANT_RETURN or (
            action is Action.MANAGER_RETURN_TO_WORK
            and normalize_status(snap.request) in (REQUEST_STATUS_EXECUTED, REQUEST_STATUS_COMPLETED)):
        return snap.request.return_count + 1
    return None


def _build_events(action: Action, principal: PrincipalRef,
                  old: RequestState, new_canon: str,
                  payload: Mapping[str, object],
                  repeated_return: bool = False) -> tuple[EventIntent, ...]:
    old_canon = normalize_status(old)
    old_public = project_public_status(old)
    # public-проекция нового состояния: Возвращена наружу = Исполнено
    new_public = (REQUEST_STATUS_COMPLETED if new_canon == STATUS_RETURNED
                  else new_canon)
    events: list[EventIntent] = [EventIntent("audit", {
        "action": action.value,
        "old_canon": old_canon, "new_canon": new_canon,
        "old_raw_status": old.status,
        "principal_kind": principal.kind,
        "principal_id": principal.user_id or principal.system_actor,
        "source": principal.source,
        "payload": _safe_payload(payload),
    })]
    if new_public != old_public:
        events.append(EventIntent("webhook", {
            "event": "request.status_changed",
            "request_number": old.request_number,
            "old_status": old_public, "new_status": new_public,
        }))
        events.append(EventIntent("realtime", {
            "request_number": old.request_number, "status": new_public}))
    notify = {"action": action.value, "request_number": old.request_number}
    if repeated_return:
        # Работу возвращают не впервые — повод инженеру посмотреть (этап 2).
        notify["repeated_return"] = True
    events.append(EventIntent("notify", notify))
    return tuple(events)


# ---------------------------------------------------------------------------
# plan_transition — ядро (чистое)
# ---------------------------------------------------------------------------

def plan_transition(snap: WorkflowSnapshot, command: ActionCommand,
                    actor: ActorContext, principal: PrincipalRef,
                    now: datetime) -> TransitionResult:
    """Спланировать переход. Чистая функция: никаких ORM/I/O.

    raise: PayloadInvalid | NotAuthorized | InvalidTransition |
           RepeatRejected | RepeatConflict.
    """
    action = command.action
    spec = ACTION_TABLE[action]
    PAYLOAD_SCHEMAS[action].validate(action, command.payload)
    if action is Action.ASSIGN_GROUP:
        # Группа уходит в поле, по которому решается ДОСТУП к заявке
        # (`request_access`) и право её взять (`_executor_can_claim`), поэтому
        # значение обязано быть каноническим, а не «просто непустой строкой».
        # `universal` здесь недопустим осознанно: «требование = подойдёт кто
        # угодно» открыло бы взятие любому дежурному (см. `_executor_can_claim`).
        from uk_management_bot.constants.specializations import is_canonical
        group = command.payload["group"].strip()
        if not is_canonical(group):
            raise PayloadInvalid(
                f"{action.value}: неизвестная специализация {group!r}")
    # Отдельная проверка «не-оба» здесь больше не нужна и была удалена:
    # инвариант «В работе ⟺ есть исполнитель» развёл назначение на действия с
    # НЕПЕРЕСЕКАЮЩИМИСЯ схемами — у ASSIGN_GROUP только `group`, у
    # SYSTEM_DISPATCH_ASSIGN/MANAGER_ASSIGN только `executor_id` (обязательный).
    # Любое второе поле схема отвергает как unexpected field, а пустой payload —
    # как missing required. Держать здесь недостижимую ветку означало бы
    # оставить в каноне подсказку, что «оба» когда-то были возможны.

    if action not in allowed_actions(snap, actor):
        # различаем «не авторизован» от «не то состояние» для внятных ошибок
        canon = normalize_status(snap.request)
        if canon in spec.from_statuses or canon == spec.to_status:
            raise NotAuthorized(f"{action.value}: actor not permitted")
        raise InvalidTransition(
            f"{action.value}: not allowed from '{canon}'")

    canon = normalize_status(snap.request)
    if canon not in spec.from_statuses:
        # allowed_actions уже отфильтровал from-состояния; сюда попадаем
        # только при canon == to_status (повтор) для авторизованного актора
        raise InvalidTransition(f"{action.value}: not allowed from '{canon}'")

    # BUG-180: переназначение на текущего исполнителя — честный отказ ЗДЕСЬ,
    # под тем же FOR UPDATE, где строился снимок (преflight адаптера гонку не
    # закрывает). Только при canon == to_status: из «Новой» назначение того же
    # legacy-executor_id двигает статус — это реальное изменение, не повтор.
    if (action in (Action.MANAGER_ASSIGN, Action.SYSTEM_REASSIGN)
            and canon == spec.to_status
            and snap.request.executor_id is not None
            and command.payload.get("executor_id") == snap.request.executor_id):
        raise SameExecutor(
            f"{action.value}: заявка уже назначена этому исполнителю")

    if action in (Action.EXECUTOR_COMPLETE, Action.MANAGER_COMPLETE):
        # Правило N2 — после авторизации: чужой по отказу не узнаёт о фото.
        # «Решено без выезда» (И4) фото не требует: снимать нечего.
        no_visit = command.payload.get("no_visit_reason") is not None
        missing = () if no_visit else missing_photo_groups(snap)
        if missing:
            raise PhotosRequired(missing)

    if action is Action.MANAGER_CHANGE_CATEGORY:
        # Статус не меняется — общий путь (status в patch, инвариант
        # «В работе ⟺ исполнитель», проекции/webhook) здесь неприменим.
        return _plan_category_change(snap, command, principal, canon)

    to_status = _effective_to_status(action, spec.to_status, snap)
    patch = _build_patch(action, to_status, actor, command.payload)
    return_count = _next_return_count(action, snap)
    if return_count is not None:
        patch += (("return_count", Op.SET, return_count),)
    _enforce_in_progress_has_executor(action, to_status, snap, patch)
    _enforce_address_bound(action, to_status, snap)
    domain_ops = _build_domain_ops(action, snap, command.payload)
    events = _build_events(action, principal, snap.request,
                           to_status, command.payload,
                           repeated_return=return_count is not None and return_count >= 2)
    return TransitionResult(
        old_state=snap.request, new_canon_status=to_status,
        patch=patch, domain_ops=domain_ops, events=events,
    )


def _plan_category_change(snap: WorkflowSnapshot, command: ActionCommand,
                          principal: PrincipalRef, canon: str) -> TransitionResult:
    """MANAGER_CHANGE_CATEGORY — смена ярлыка без смены статуса.

    Старое значение из БД всегда нормализуется (`resolve_category_key`): там
    живут legacy RU-лейблы («Сантехника», «Интернет»), и без нормализации
    «Сантехника → plumbing» выглядело бы сменой. Legacy-эквивалент = no-op
    без записи: строка в БД остаётся как была.

    Группа снимается ТОЛЬКО у «Новой» с групповым назначением и при смене
    специализации — дальше её переиграет оркестратор (`services/category_change`).
    Из «В работе» и далее исполнитель остаётся: его смена — отдельное
    решение менеджера (MANAGER_ASSIGN там, где канон пускает).
    """
    from uk_management_bot.constants.categories import get_specialization_for_category
    from uk_management_bot.utils.categories import (
        CANONICAL_CATEGORY_KEYS,
        get_category_display,
        resolve_category_key,
    )

    action = Action.MANAGER_CHANGE_CATEGORY
    new = command.payload["category"].strip()
    if new not in CANONICAL_CATEGORY_KEYS:
        raise PayloadInvalid(f"{action.value}: неизвестная категория {new!r}")
    raw_old = snap.request.category
    old = resolve_category_key(raw_old) if raw_old else None
    if old == new:
        return TransitionResult(
            old_state=snap.request, new_canon_status=canon,
            patch=(), domain_ops=(), events=(), no_op=True,
        )

    old_spec = get_specialization_for_category(old) if old else None
    new_spec = get_specialization_for_category(new)
    spec_changed = old_spec != new_spec

    patch: list[tuple[str, Op, object]] = [("category", Op.SET, new)]
    domain_ops: list[DomainOp] = []
    if (canon == REQUEST_STATUS_NEW and spec_changed
            and snap.active_assignment_type == "group"):
        patch += [("assigned_group", Op.CLEAR, None),
                  ("assignment_type", Op.CLEAR, None)]
        domain_ops.append(DomainOp("cancel_active_assignments"))

    old_label = get_category_display(old, "ru") if old else "—"
    new_label = get_category_display(new, "ru")
    domain_ops.append(DomainOp("add_comment", {
        "comment_type": COMMENT_TYPE_CATEGORY_CHANGE,
        "text": f"Категория: {old_label} → {new_label}",
    }))

    events: list[EventIntent] = [EventIntent("audit", {
        "action": action.value,
        "audit_action": AUDIT_ACTION_REQUEST_CATEGORY_CHANGED,
        "old_canon": canon, "new_canon": canon,
        "old_raw_status": snap.request.status,
        "old_category": old, "new_category": new,
        "old_specialization": old_spec, "new_specialization": new_spec,
        "principal_kind": principal.kind,
        "principal_id": principal.user_id or principal.system_actor,
        "source": principal.source,
        "payload": _safe_payload(command.payload),
    })]
    # Уведомление — только исполнителю «В работе», и только если заявка стала
    # другого профиля (решение владельца 2026-09-03). Webhook/realtime не
    # эмитим: публичный статус не менялся.
    if (canon == REQUEST_STATUS_IN_PROGRESS and spec_changed
            and snap.request.executor_id is not None):
        events.append(EventIntent("notify", {
            "action": action.value, "request_number": snap.request.request_number}))
    return TransitionResult(
        old_state=snap.request, new_canon_status=canon,
        patch=tuple(patch), domain_ops=tuple(domain_ops), events=tuple(events),
    )


def _effective_to_status(action: Action, to_canon: str,
                         snap: WorkflowSnapshot) -> str:
    """Менеджерская приёмка (Group Intake фаза 2) — ОДНОЙ веткой на весь канон.

    У staff-репорта (`acceptance_mode='manager'`) жительского шага приёмки нет:
    подтверждение менеджера сразу завершает заявку — MANAGER_CONFIRM ведёт в
    «Принято», а не в «Исполнено». Один честный переход «менеджер подтвердил и
    принял» вместо auto-chain двух команд (два audit-события врали бы, что
    кто-то отдельно принимал). Жительские APPLICANT_ACCEPT/APPLICANT_RETURN
    для таких заявок закрыты гардами (guards._can_accept/_owner_can_return);
    MANAGER_FORCE_ACCEPT/MANAGER_RETURN_TO_WORK работают как есть.
    """
    if (action is Action.MANAGER_CONFIRM
            and snap.request.acceptance_mode == ACCEPTANCE_MODE_MANAGER):
        return REQUEST_STATUS_APPROVED
    return to_canon


def _enforce_in_progress_has_executor(action: Action, to_canon: str,
                                      snap: WorkflowSnapshot,
                                      patch: tuple) -> None:
    """Инвариант «В работе ⟺ есть исполнитель» — ОДНОЙ проверкой на весь канон.

    Решение владельца 2026-08-17. Держать инвариант согласием каждого действия
    не получается: в «В работе» ведут ШЕСТЬ действий, и три из них — возвраты к
    работе (`MANAGER_PURCHASE_DONE`, `CLARIFY_RESOLVED`,
    `MANAGER_RETURN_TO_WORK`) — ставят только статус, потому что исполнитель у
    заявки «уже есть». Он есть НЕ ВСЕГДА: менеджер может увести в «Закуп» или
    «Уточнение» прямо из «Новой», а оттуда вернуть — и получить «В работе» без
    человека, то есть ровно ту ничью заявку, ради которой правился канон.

    Поэтому проверка здесь, в одной точке: если действие приводит в «В работе»,
    исполнитель обязан либо появиться этим патчем, либо уже быть у заявки.
    Новое действие с таким переходом пройти мимо не сможет по построению.
    """
    if to_canon != REQUEST_STATUS_IN_PROGRESS:
        return
    sets_executor = any(
        field == "executor_id" and op in (Op.SET, Op.SET_ACTOR)
        for field, op, _ in patch
    )
    if sets_executor:
        return
    if getattr(snap.request, "executor_id", None) is not None:
        return
    raise InvalidTransition(
        f"{action.value}: «{REQUEST_STATUS_IN_PROGRESS}» без исполнителя — "
        f"назначьте исполнителя (заявка осталась бы ничьей)"
    )


def _enforce_address_bound(action: Action, to_canon: str,
                           snap: WorkflowSnapshot) -> None:
    """Заявка без адреса из справочника не уходит в работу (решение владельца
    2026-11-07) — ОДНОЙ проверкой, как инвариант выше.

    «В работу» — это и переход в «В работе» (назначение, взятие, возобновление),
    и адресация группе: ASSIGN_GROUP статус не меняет, но выдаёт заявку
    дежурным. Закрытие и отмена не блокируются — уже начатая работа не должна
    застревать.
    """
    if snap.request.address_bound:
        return
    if to_canon != REQUEST_STATUS_IN_PROGRESS and action is not Action.ASSIGN_GROUP:
        return
    raise AddressNotBound(
        f"{action.value}: адрес заявки не из справочника — привяжите двор, дом "
        f"или квартиру, затем назначайте"
    )


def check_repeat(snap: WorkflowSnapshot, command: ActionCommand,
                 actor: ActorContext) -> Optional[TransitionResult]:
    """Обработка повтора: канон уже в to-состоянии действия.

    Возвращает no-op результат (no_op_if_same, effective-payload совпадает),
    либо raise RepeatRejected/RepeatConflict, либо None (не повтор —
    обычный plan_transition).
    """
    spec = ACTION_TABLE[command.action]
    canon = normalize_status(snap.request)
    if canon != spec.to_status or canon in spec.from_statuses:
        return None  # не повтор (либо легальный re-entry, напр. repeatable)
    policy = spec.repeat_policy
    if policy == RepeatPolicy.REPEATABLE:
        return None
    if policy == RepeatPolicy.REJECT:
        raise RepeatRejected(f"{command.action.value}: already '{canon}'")
    # NO_OP_IF_SAME: «планируемый patch уже удовлетворён snapshot'ом».
    # Простая effective-проверка: непустой payload, который что-то менял бы,
    # → конфликт; пустой/совпадающий → тихий no-op без событий.
    if command.payload and any(v not in (None, "", []) for v in command.payload.values()):
        raise RepeatConflict(
            f"{command.action.value}: state already '{canon}' but payload differs")
    return TransitionResult(
        old_state=snap.request, new_canon_status=canon,
        patch=(), domain_ops=(), events=(), no_op=True,
    )


# ---------------------------------------------------------------------------
# resolve_command — mapper status-based входа (вызывается ПОД локом, PR2b)
# ---------------------------------------------------------------------------

# FEAT-группы: EXECUTOR_CLAIM (to=«В работе») достижим ТОЛЬКО явным
# ActionCommand. Status-based вход target=«В работе» НЕ должен случайно
# резолвиться во взятие из пула — иначе legacy-клиент «возобновить работу»
# мог бы перехватить чужую/групповую заявку.
# SYSTEM_AUTO_PROMOTE — тот же принцип: system-акторы не вызывают
# resolve_command на практике, но исключение держит инвариант явным (same-
# canon В работе→В работе не должен резолвиться в system-only действие).
_STATUS_RESOLVE_EXCLUDE = frozenset({Action.EXECUTOR_CLAIM,
                                     Action.SYSTEM_AUTO_PROMOTE,
                                     Action.SYSTEM_REASSIGN,
                                     Action.SYSTEM_CLARIFY_RESUME,
                                     # to_status=SAME_STATUS никогда не равен
                                     # target; исключение держит инвариант явным
                                     Action.MANAGER_CHANGE_CATEGORY})


def _blocked_only_by_shift(snap: WorkflowSnapshot, actor: ActorContext,
                           canon: str, target: str) -> bool:
    """Переход своего исполнителя существует, но не пущен только из-за смены.

    Без этого отказ выглядел как «перехода нет» (422), и TWA показывал общее
    «не удалось» вместо «начните смену».
    """
    if snap.actor_has_active_shift or not _is_assigned_executor(snap, actor):
        return False
    return any(spec.authorize is _executor_can_work
               and canon in spec.from_statuses and spec.to_status == target
               for spec in ACTION_TABLE.values())


def resolve_command(snap: WorkflowSnapshot, actor: ActorContext,
                    intent: LegacyStatusIntent) -> ActionCommand:
    """target-status + актор + состояние → ActionCommand.

    Один target может мапиться в разные Action по контексту («Принято» =
    APPLICANT_ACCEPT для владельца/соседа vs MANAGER_FORCE_ACCEPT для
    менеджера). Выбор только среди allowed_actions; неоднозначность —
    детерминированный приоритет (пользовательское действие > менеджерское).
    """
    target = intent.target_status
    candidates = [
        a for a in allowed_actions(snap, actor)
        if ACTION_TABLE[a].to_status == target
        and a not in _STATUS_RESOLVE_EXCLUDE
    ]
    # APPLICANT_ACCEPT требует rating (PAYLOAD_SCHEMAS). При status-based входе
    # БЕЗ rating (напр. дашборд-менеджер принимает «за заявителя» перетаскиванием
    # в «Принято») user-приоритет выбрал бы APPLICANT_ACCEPT и упал на
    # PayloadInvalid «missing required 'rating'». Без rating это действие
    # невыполнимо — убираем его из кандидатов, давая дорогу MANAGER_FORCE_ACCEPT
    # (rating не нужен). Приёмка с оценкой (TWA/бот) шлёт rating и сюда не падает.
    if not intent.payload.get("rating"):
        candidates = [a for a in candidates if a != Action.APPLICANT_ACCEPT]
    # «В работе» из «Уточнения» — два действия: MANAGER_ASSIGN (исполнитель
    # обязателен) и CLARIFY_RESOLVED (исполнителя не принимает). Различает их
    # только payload: прислали исполнителя — назначение, нет — возобновление.
    # Из «Новой» MANAGER_ASSIGN — единственный кандидат и остаётся им: отказ
    # «нет executor_id» там понятнее, чем «перехода нет».
    canon = normalize_status(snap.request)
    if Action.MANAGER_ASSIGN in candidates and canon == REQUEST_STATUS_CLARIFICATION:
        if intent.payload.get("executor_id") is not None:
            candidates = [Action.MANAGER_ASSIGN]
        else:
            candidates = [a for a in candidates if a != Action.MANAGER_ASSIGN]
    if not candidates:
        canon = normalize_status(snap.request)
        if _blocked_only_by_shift(snap, actor, canon, target):
            raise NoActiveShift("no_active_shift")
        raise InvalidTransition(
            f"no action maps '{canon}' -> '{target}' for this actor")
    # приоритет: applicant/executor-действия раньше менеджерских force-вариантов
    _PRIORITY = {
        Action.APPLICANT_ACCEPT: 0, Action.APPLICANT_RETURN: 0,
        Action.EXECUTOR_COMPLETE: 0, Action.EXECUTOR_PURCHASE: 0,
        Action.EXECUTOR_RESUME: 0,
        Action.MANAGER_CONFIRM: 1, Action.MANAGER_ASSIGN: 1,
        Action.MANAGER_RETURN_TO_WORK: 1, Action.MANAGER_PURCHASE_DONE: 1,
        Action.MANAGER_PURCHASE: 1,
        Action.MANAGER_COMPLETE: 1,
        Action.CLARIFY_REQUEST: 1, Action.CLARIFY_RESOLVED: 1,
        Action.MANAGER_FORCE_ACCEPT: 2, Action.CANCEL: 2, Action.ADMIN_RESTORE: 2,
    }
    candidates.sort(key=lambda a: _PRIORITY.get(a, 9))
    return ActionCommand(intent.command_id, candidates[0], intent.payload)


# ---------------------------------------------------------------------------
# Edits вне workflow (urgency/notes/description) — общий валидатор
# ---------------------------------------------------------------------------

# `category` здесь больше нет: смена категории — действие канона
# (MANAGER_CHANGE_CATEGORY), а не правка поля.
EDITABLE_FIELDS = frozenset({"urgency", "notes", "description"})


def validate_edits(state: RequestState, edits: Mapping[str, object]) -> None:
    """terminal-guard + whitelist полей. Зовётся и urgency-only путём (под локом)."""
    if not edits:
        return
    unknown = set(edits) - EDITABLE_FIELDS
    if unknown:
        raise EditForbidden(f"non-editable fields: {sorted(unknown)}")
    if is_terminal(normalize_status(state)):
        raise EditForbidden(
            f"request is terminal ('{normalize_status(state)}') — edits frozen")
