"""Авторизация per-action (PR0 Р2): SYSTEM_CAPABILITIES + предикаты-гарды.

Block-move из utils/request_workflow.py (AUD5-ARCH-3 волна 10), тела
байт-в-байт.
"""

from __future__ import annotations

from datetime import timezone
from typing import Mapping

from uk_management_bot.authz.catalog import get_action
from uk_management_bot.utils.constants import (
    ACCEPTANCE_MODE_MANAGER,
    REQUEST_STATUS_NEW,
)

from .projections import normalize_status
from .types import Action, ActorContext, WorkflowSnapshot


def _actor_may(actor: ActorContext, action_key: str) -> bool:
    """Роль-право действующего человека (каталог authz). Отношения к заявке
    (владелец, назначенный, смена) проверяются отдельно — каждым гардом."""
    return actor.kind == "user" and get_action(action_key).allows(actor.roles)

# ---------------------------------------------------------------------------
# Авторизация per-action (PR0 Р2)
# ---------------------------------------------------------------------------

# SYSTEM-capabilities: какой системный процесс какие действия может.
SYSTEM_CAPABILITIES: Mapping[str, frozenset[Action]] = {
    # ASSIGN_GROUP — «показать заявку дежурным нужной специализации», статус не
    # меняет (инвариант «В работе ⟺ есть исполнитель»).
    "dispatcher": frozenset({Action.SYSTEM_DISPATCH_ASSIGN,
                             Action.ASSIGN_GROUP}),
    # auto_manager: авто-менеджер (планировщик ночных заявок) — повышение
    # group→individual своим действием + резидуальный случай «Новая» через
    # уже существующий dispatch-assign (используется отдельной задачей).
    "auto_manager": frozenset({Action.SYSTEM_AUTO_PROMOTE,
                               Action.SYSTEM_DISPATCH_ASSIGN,
                               Action.ASSIGN_GROUP}),
    # ai_manager: ИИ-триаж новой заявки (services/ai_manager). Границы
    # полномочий — ЗДЕСЬ, а не в промпте: уточнить у жителя, поправить
    # категорию, назначить дежурному/группе. Отмена, закрытие, подтверждение,
    # возврат в работу — намеренно отсутствуют: даже баг пакета их не вызовет.
    # Фаза 2 (SLA-лестница): SYSTEM_REASSIGN — переназначение просроченной
    # «В работе»; MANAGER_FORCE_ACCEPT — принятие по таймауту жителя.
    "ai_manager": frozenset({Action.CLARIFY_REQUEST,
                             Action.MANAGER_CHANGE_CATEGORY,
                             Action.SYSTEM_DISPATCH_ASSIGN,
                             Action.ASSIGN_GROUP,
                             Action.SYSTEM_REASSIGN,
                             Action.SYSTEM_CLARIFY_RESUME,
                             Action.MANAGER_FORCE_ACCEPT}),
    # "reconcile": frozenset(),  # появится при необходимости
}


def _is_superadmin(actor: ActorContext) -> bool:
    return actor.kind == "user" and actor.is_superadmin


def _is_manager(actor: ActorContext) -> bool:
    return _actor_may(actor, "management.decide")


def _engineer_can_assign(snap: WorkflowSnapshot, actor: ActorContext) -> bool:
    """Инженер передаёт «Инженерный разбор» мастеру (любому исполнителю) —
    только эту категорию и только свою или ещё ничью: забрать заявку у
    другого исполнителя — решение менеджера. Рутину назначает менеджер."""
    from uk_management_bot.utils.categories import is_engineering_category

    return (_actor_may(actor, "requests.engineering")
            and is_engineering_category(snap.request.category)
            and snap.request.executor_id in (None, actor.user_id))


def _is_assigned_executor(snap: WorkflowSnapshot, actor: ActorContext) -> bool:
    if not _actor_may(actor, "requests.execute"):
        return False
    assigned = snap.active_assignment_executor_id or snap.request.executor_id
    return assigned is not None and assigned == actor.user_id


def _executor_can_work(snap: WorkflowSnapshot, actor: ActorContext) -> bool:
    return _is_assigned_executor(snap, actor) and snap.actor_has_active_shift


def _executor_can_claim(snap: WorkflowSnapshot, actor: ActorContext) -> bool:
    """Исполнитель может взять заявку из группового пула.

    Условия: актор в пуле этой заявки (`executor_in_claim_pool`) + активное
    group-назначение без исполнителя (unclaimed). После взятия unclaimed=False
    → действие исчезает из allowed.
    """
    return (snap.active_assignment_unclaimed
            and executor_in_claim_pool(snap, actor))


def executor_in_claim_pool(snap: WorkflowSnapshot, actor: ActorContext) -> bool:
    """Актор входит в пул заявки — без учёта того, взята ли она уже.

    Роль executor + on-shift-now + group_specialization активного назначения
    (после взятия она сохраняется как история) входит в специализации актора.
    Нужна отдельно, чтобы API-взятие различало «уже взял другой» (409) только
    для тех, кто мог бы взять сам: остальным — единый отказ, без оракула
    «занята ли чужая заявка».
    """
    if not _actor_may(actor, "requests.execute"):
        return False
    if not snap.actor_has_active_shift:
        return False
    # BUG-166 (тот же класс, найден при работе над инвариантом): сравнение шло
    # сырым membership, поэтому универсал («умеет всё») не мог взять заявку ни
    # одной группы, а legacy-значение группы не совпало бы с каноном.
    #
    # ⚠️ Требование здесь ОБЯЗАТЕЛЬНО, поэтому разбирается явно, а не через
    # `matches_raw_requirement`: тот считает пустое требование «ограничений нет»
    # и пустил бы к заявке ЛЮБОГО исполнителя — это гвард авторизации.
    from uk_management_bot.utils.specializations import (
        matches_required_specs, parse_specialization_values,
    )
    # ⚠️ allow_universal=False ОБЯЗАТЕЛЬНО, и это не мелочь: с джокером на
    # стороне ТРЕБОВАНИЯ `matches_required_specs` возвращает True ещё до
    # сравнения с навыками актора, то есть заявку с `group="universal"` мог бы
    # взять ЛЮБОЙ дежурный, включая исполнителя вовсе без специализаций. Здесь
    # гвард авторизации, и «требование = кто угодно» ему не подходит: токен
    # нормализуется в пустоту и ниже даёт fail-closed. Джокер на стороне
    # ИСПОЛНИТЕЛЯ («умею всё») продолжает работать — он в `actor.specializations`.
    required = parse_specialization_values(
        snap.active_assignment_group, side="need")
    if not required:
        return False
    return matches_required_specs(set(actor.specializations), required)


def _system_can_promote(snap: WorkflowSnapshot, actor: ActorContext) -> bool:
    """Авто-менеджер может повысить group→individual только пока назначение
    ещё unclaimed И заявка ещё без индивидуального исполнителя.

    Race-защита: если менеджер между read планировщика и его write уже
    заменил group-назначение на individual (или другой исполнитель успел
    claim), snapshot, загруженный ПОД FOR UPDATE в run_command, это отразит —
    authorize провалится, patch не применится. rowcount-guard в
    workflow_runner._apply_domain_op_* — вторая линия защиты той же гонки.
    """
    return snap.active_assignment_unclaimed and snap.request.executor_id is None


def _is_owner(snap: WorkflowSnapshot, actor: ActorContext) -> bool:
    return actor.kind == "user" and snap.request.user_id == actor.user_id


def _can_accept(snap: WorkflowSnapshot, actor: ActorContext) -> bool:
    """owner ИЛИ одобренный сосед — семантика HF-0 can_accept.

    Менеджерская приёмка (Group Intake фаза 2): у staff-репорта жительского
    шага приёмки нет ВООБЩЕ — результат принимает менеджер (MANAGER_CONFIRM
    терминален). Закрыто здесь, на уровне канона, а не в UI: владелец-сотрудник
    не должен уметь принять собственную работу ни с одной поверхности.
    """
    if snap.request.acceptance_mode == ACCEPTANCE_MODE_MANAGER:
        return False
    if actor.kind != "user":
        return False
    if _is_owner(snap, actor):
        return True
    apt = snap.request.apartment_id
    return apt is not None and apt in actor.approved_apartment_ids


def _owner_can_return(snap: WorkflowSnapshot, actor: ActorContext) -> bool:
    """APPLICANT_RETURN: владелец, но НЕ при менеджерской приёмке — судьбу
    staff-репорта решает менеджер (MANAGER_RETURN_TO_WORK ему доступен),
    автор-сотрудник вернуть/оспорить собственную работу не может."""
    if snap.request.acceptance_mode == ACCEPTANCE_MODE_MANAGER:
        return False
    return _is_owner(snap, actor)


def _can_cancel(snap: WorkflowSnapshot, actor: ActorContext) -> bool:
    if _is_manager(actor):
        return True
    # applicant-owner может отменить только свою НОВУЮ заявку
    return (_is_owner(snap, actor) and _actor_may(actor, "requests.own")
            and normalize_status(snap.request) == REQUEST_STATUS_NEW)


def missing_photo_groups(snap: WorkflowSnapshot) -> tuple[str, ...]:
    """Правило N2: каких обязательных групп фото не хватает для «Выполнена».

    Пусто — можно выполнять (в том числе когда правило выключено и фактов нет).
    Фото «до» не требуется у заявки, взятой в работу до включения правила
    (Р27); неизвестный момент взятия (legacy) трактуется так же.
    """
    facts = snap.photos
    if facts is None:
        return ()
    missing = []
    if facts.before <= 0 and _before_photo_required(snap):
        missing.append("before")
    if facts.after <= 0:
        missing.append("after")
    if facts.has_materials and facts.materials <= 0:
        missing.append("materials")
    return tuple(missing)


def _before_photo_required(snap: WorkflowSnapshot) -> bool:
    rules_from = snap.photos.rules_from
    if rules_from is None:
        return True
    taken = snap.request.assigned_at
    if taken is None:
        return False
    if taken.tzinfo is None:  # sqlite отдаёт naive — в БД время в UTC
        taken = taken.replace(tzinfo=timezone.utc)
    return taken >= rules_from
