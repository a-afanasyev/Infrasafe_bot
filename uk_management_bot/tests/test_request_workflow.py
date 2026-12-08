"""PR1 (SSOT-кластер #1): golden-тесты чистой action-модели.

Фиксируют action-table из PR0 (docs/audit/2026-06-10-ssot-pr0-decisions.md):
переходы, per-action авторизацию (roles × ownership × assignment × shift ×
system-capabilities), payload-схемы, repeat_policy, normalize (dual-read
решений), проекции («Возвращена» наружу = «Исполнено») и согласованность
с HF-0-предикатом приёмки.
"""

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from uk_management_bot.utils.constants import (
    REQUEST_STATUS_APPROVED,
    REQUEST_STATUS_CANCELLED,
    REQUEST_STATUS_COMPLETED,
    REQUEST_STATUS_EXECUTED,
    REQUEST_STATUS_IN_PROGRESS,
    REQUEST_STATUS_NEW,
)
from uk_management_bot.utils.request_workflow import (
    ACTION_TABLE,
    Action,
    ActionCommand,
    ActorContext,
    InvalidTransition,
    LegacyStatusIntent,
    NotAuthorized,
    Op,
    PayloadInvalid,
    PrincipalRef,
    RepeatConflict,
    RepeatRejected,
    RequestState,
    SameExecutor,
    STATUS_RETURNED,
    WorkflowSnapshot,
    allowed_actions,
    check_repeat,
    is_terminal,
    normalize_status,
    plan_transition,
    project_infrasafe_status,
    project_public_status,
    resolve_command,
    validate_edits,
)

NOW = datetime(2026, 6, 10, 12, 0, tzinfo=timezone.utc)

OWNER_ID, NEIGHBOR_ID, STRANGER_ID, EXECUTOR_ID, MANAGER_ID = 1, 2, 3, 4, 5
APT = 10


def _state(status, *, confirmed=False, returned=False, executor=None):
    return RequestState(
        request_number="260610-001", user_id=OWNER_ID, status=status,
        manager_confirmed=confirmed, is_returned=returned,
        apartment_id=APT, executor_id=executor,
    )


def _snap(status, *, confirmed=False, returned=False, executor=None,
          assignment=None, shift=False, has_rating=False,
          assignment_type=None, assignment_group=None, unclaimed=False):
    return WorkflowSnapshot(
        request=_state(status, confirmed=confirmed, returned=returned,
                       executor=executor),
        has_rating=has_rating,
        active_assignment_executor_id=assignment,
        actor_has_active_shift=shift,
        active_assignment_type=assignment_type,
        active_assignment_group=assignment_group,
        active_assignment_unclaimed=unclaimed,
    )


def _user(uid, *roles, apartments=frozenset(), active=None,
          specializations=frozenset()):
    return ActorContext(
        kind="user", user_id=uid, system_actor=None,
        roles=frozenset(roles), active_role=active or (list(roles) or [None])[0],
        approved_apartment_ids=frozenset(apartments),
        specializations=frozenset(specializations),
    )


MANAGER = _user(MANAGER_ID, "manager")
OWNER = _user(OWNER_ID, "applicant")
NEIGHBOR = _user(NEIGHBOR_ID, "applicant", apartments={APT})
STRANGER = _user(STRANGER_ID, "applicant")
EXECUTOR = _user(EXECUTOR_ID, "executor")
DISPATCHER = ActorContext(kind="system", user_id=None, system_actor="dispatcher")
UNKNOWN_SYSTEM = ActorContext(kind="system", user_id=None, system_actor="reconcile")

USER_PRINCIPAL = PrincipalRef(kind="user", user_id=MANAGER_ID, source="telegram")
SYSTEM_PRINCIPAL = PrincipalRef(kind="system", user_id=None,
                                source="dispatcher", system_actor="dispatcher")


def _plan(snap, action, actor, payload=None, principal=USER_PRINCIPAL):
    return plan_transition(
        snap, ActionCommand("cmd-1", action, payload or {}), actor, principal, NOW)


def _patch_fields(result):
    return {f: (op, v) for f, op, v in result.patch}


# ===========================================================================
# normalize / проекции / терминальность
# ===========================================================================

class TestNormalize:
    @pytest.mark.parametrize("status,confirmed,returned,expected", [
        (REQUEST_STATUS_NEW, False, False, REQUEST_STATUS_NEW),
        (REQUEST_STATUS_EXECUTED, False, False, REQUEST_STATUS_EXECUTED),
        # Telegram-композит → канон Исполнено
        (REQUEST_STATUS_EXECUTED, True, False, REQUEST_STATUS_COMPLETED),
        # возврат (legacy-кодировка до cutover) → канон Возвращена
        (REQUEST_STATUS_COMPLETED, False, True, STATUS_RETURNED),
        (REQUEST_STATUS_COMPLETED, True, True, STATUS_RETURNED),
        (REQUEST_STATUS_COMPLETED, False, False, REQUEST_STATUS_COMPLETED),
        # канон-хранилище (после cutover): «Возвращена» → identity
        (STATUS_RETURNED, False, True, STATUS_RETURNED),
        (STATUS_RETURNED, False, False, STATUS_RETURNED),
        # странный legacy-промежуток (Выполнена+conf+returned) — НЕ сворачиваем
        (REQUEST_STATUS_EXECUTED, True, True, REQUEST_STATUS_EXECUTED),
        (REQUEST_STATUS_APPROVED, True, False, REQUEST_STATUS_APPROVED),
    ])
    def test_normalize(self, status, confirmed, returned, expected):
        assert normalize_status(
            _state(status, confirmed=confirmed, returned=returned)) == expected

    def test_projection_returned_is_completed_outward(self):
        st = _state(REQUEST_STATUS_COMPLETED, returned=True)  # канон Возвращена
        assert project_public_status(st) == REQUEST_STATUS_COMPLETED
        assert project_infrasafe_status(st) == REQUEST_STATUS_COMPLETED

    def test_projection_telegram_composite_is_completed(self):
        st = _state(REQUEST_STATUS_EXECUTED, confirmed=True)
        assert project_public_status(st) == REQUEST_STATUS_COMPLETED

    def test_terminal(self):
        assert is_terminal(REQUEST_STATUS_APPROVED)
        assert is_terminal(REQUEST_STATUS_CANCELLED)
        assert not is_terminal(STATUS_RETURNED)


# ===========================================================================
# PrincipalRef инварианты
# ===========================================================================

class TestPrincipal:
    def test_system_requires_system_actor(self):
        with pytest.raises(ValueError):
            PrincipalRef(kind="system", user_id=None, source="x")

    def test_user_requires_user_id(self):
        with pytest.raises(ValueError):
            PrincipalRef(kind="user", user_id=None, source="x")


# ===========================================================================
# allowed_actions — авторизационная матрица
# ===========================================================================

class TestAllowedActions:
    def test_manager_on_new(self):
        acts = allowed_actions(_snap(REQUEST_STATUS_NEW), MANAGER)
        # ASSIGN_GROUP: адресовать заявку группе, не двигая статус (инвариант
        # «В работе ⟺ есть исполнитель»).
        assert acts == {Action.MANAGER_ASSIGN, Action.ASSIGN_GROUP,
                        Action.MANAGER_PURCHASE,
                        Action.CLARIFY_REQUEST, Action.CANCEL,
                        Action.MANAGER_CHANGE_CATEGORY}

    def test_owner_applicant_on_new_can_only_cancel(self):
        assert allowed_actions(_snap(REQUEST_STATUS_NEW), OWNER) == {Action.CANCEL}

    def test_stranger_on_new_nothing(self):
        assert allowed_actions(_snap(REQUEST_STATUS_NEW), STRANGER) == frozenset()

    def test_system_dispatcher_on_new(self):
        assert allowed_actions(_snap(REQUEST_STATUS_NEW), DISPATCHER) == \
            {Action.SYSTEM_DISPATCH_ASSIGN, Action.ASSIGN_GROUP}

    def test_system_capability_separation(self):
        """reconcile НЕ может действие диспетчера (capability-таблица)."""
        assert allowed_actions(_snap(REQUEST_STATUS_NEW), UNKNOWN_SYSTEM) == frozenset()

    def test_assigned_executor_with_shift(self):
        snap = _snap(REQUEST_STATUS_IN_PROGRESS, assignment=EXECUTOR_ID, shift=True)
        assert allowed_actions(snap, EXECUTOR) == \
            {Action.EXECUTOR_PURCHASE, Action.EXECUTOR_COMPLETE}

    def test_assigned_executor_without_shift_only_complete(self):
        # 2026-10-24: закрыть свою заявку можно и после конца смены; закуп — нет.
        snap = _snap(REQUEST_STATUS_IN_PROGRESS, assignment=EXECUTOR_ID, shift=False)
        assert allowed_actions(snap, EXECUTOR) == {Action.EXECUTOR_COMPLETE}

    def test_unassigned_executor_nothing(self):
        snap = _snap(REQUEST_STATUS_IN_PROGRESS, assignment=999, shift=True)
        assert allowed_actions(snap, EXECUTOR) == frozenset()

    def test_owner_on_completed(self):
        acts = allowed_actions(_snap(REQUEST_STATUS_COMPLETED), OWNER)
        assert acts == {Action.APPLICANT_ACCEPT, Action.APPLICANT_RETURN}

    def test_neighbor_can_accept_not_return(self):
        acts = allowed_actions(_snap(REQUEST_STATUS_COMPLETED), NEIGHBOR)
        assert acts == {Action.APPLICANT_ACCEPT}

    def test_manager_on_returned(self):
        acts = allowed_actions(
            _snap(REQUEST_STATUS_COMPLETED, returned=True), MANAGER)
        assert acts == {Action.MANAGER_RETURN_TO_WORK,
                        Action.MANAGER_FORCE_ACCEPT, Action.CANCEL,
                        Action.MANAGER_CHANGE_CATEGORY}

    def test_owner_on_returned_nothing(self):
        """Возвращена ждёт менеджера: житель повторно не принимает/не возвращает."""
        snap = _snap(REQUEST_STATUS_COMPLETED, returned=True)
        assert allowed_actions(snap, OWNER) == frozenset()

    def test_telegram_composite_treated_as_completed(self):
        """dual-read решений: Выполнена+confirmed == Исполнено для приёмки."""
        snap = _snap(REQUEST_STATUS_EXECUTED, confirmed=True)
        assert Action.APPLICANT_ACCEPT in allowed_actions(snap, OWNER)

    def test_terminal_nothing_for_anyone(self):
        for actor in (MANAGER, OWNER, EXECUTOR, DISPATCHER):
            assert allowed_actions(_snap(REQUEST_STATUS_APPROVED), actor) == frozenset()


# ===========================================================================
# plan_transition — happy paths и патчи
# ===========================================================================

class TestPlanTransition:
    def test_manager_confirm_patch(self):
        res = _plan(_snap(REQUEST_STATUS_EXECUTED), Action.MANAGER_CONFIRM,
                    MANAGER, {"confirmation_notes": "ok"})
        f = _patch_fields(res)
        assert res.new_canon_status == REQUEST_STATUS_COMPLETED
        assert f["status"] == (Op.SET, REQUEST_STATUS_COMPLETED)  # canonical-write
        assert f["manager_confirmed"] == (Op.SET, True)
        assert f["manager_confirmed_by"][0] == Op.SET_ACTOR
        assert f["manager_confirmed_at"][0] == Op.SET_NOW
        assert f["manager_confirmation_notes"] == (Op.SET, "ok")

    def test_applicant_accept_creates_rating(self):
        res = _plan(_snap(REQUEST_STATUS_COMPLETED), Action.APPLICANT_ACCEPT,
                    OWNER, {"rating": 5},
                    principal=PrincipalRef("user", OWNER_ID, "telegram"))
        assert res.new_canon_status == REQUEST_STATUS_APPROVED
        assert any(d.kind == "create_rating" and d.data["rating"] == 5
                   for d in res.domain_ops)
        assert _patch_fields(res)["completed_at"][0] == Op.SET_NOW

    def test_neighbor_accept_allowed(self):
        res = _plan(_snap(REQUEST_STATUS_COMPLETED), Action.APPLICANT_ACCEPT,
                    NEIGHBOR, {"rating": 4},
                    principal=PrincipalRef("user", NEIGHBOR_ID, "telegram"))
        assert res.new_canon_status == REQUEST_STATUS_APPROVED

    def test_applicant_return_storage_encoding(self):
        """После cutover (PR3+4) «Возвращена» пишется в хранилище НАПРЯМУЮ;
        is_returned=True остаётся как исторический флаг."""
        res = _plan(_snap(REQUEST_STATUS_COMPLETED), Action.APPLICANT_RETURN,
                    OWNER, {"return_reason": "не починили"},
                    principal=PrincipalRef("user", OWNER_ID, "telegram"))
        f = _patch_fields(res)
        assert res.new_canon_status == STATUS_RETURNED
        assert f["status"] == (Op.SET, STATUS_RETURNED)   # canonical-write
        assert f["is_returned"] == (Op.SET, True)
        assert f["return_reason"] == (Op.SET, "не починили")
        assert f["returned_by"][0] == Op.SET_ACTOR

    def test_canon_returned_snapshot_allows_manager_actions(self):
        """Канон-снимок (status=Возвращена напрямую) разрешает менеджеру
        re-open и force-accept — without dual-read encoding."""
        snap = _snap(STATUS_RETURNED, executor=EXECUTOR_ID)
        acts = allowed_actions(snap, MANAGER)
        assert Action.MANAGER_RETURN_TO_WORK in acts
        assert Action.MANAGER_FORCE_ACCEPT in acts
        res = _plan(snap, Action.MANAGER_RETURN_TO_WORK, MANAGER,
                    {"reason": "доделать"})
        assert res.new_canon_status == REQUEST_STATUS_IN_PROGRESS

    def test_return_emits_no_status_webhook(self):
        """Наружу Возвращена проецируется как Исполнено: public-статус не
        изменился → webhook request.status_changed НЕ эмитится (audit — да)."""
        res = _plan(_snap(REQUEST_STATUS_COMPLETED), Action.APPLICANT_RETURN,
                    OWNER, {"return_reason": "x"},
                    principal=PrincipalRef("user", OWNER_ID, "telegram"))
        kinds = [e.kind for e in res.events]
        assert "audit" in kinds
        assert "webhook" not in kinds

    def test_confirm_from_legacy_composite_emits_webhook(self):
        res = _plan(_snap(REQUEST_STATUS_EXECUTED), Action.MANAGER_CONFIRM, MANAGER)
        wh = [e for e in res.events if e.kind == "webhook"]
        assert len(wh) == 1
        assert wh[0].data["old_status"] == REQUEST_STATUS_EXECUTED
        assert wh[0].data["new_status"] == REQUEST_STATUS_COMPLETED

    def test_manager_return_to_work_from_returned(self):
        # Исполнитель в снимке обязателен: инвариант «В работе ⟺ есть
        # исполнитель» не даёт вернуть работу НИКОМУ. У возвращённой заявки он
        # и есть по построению — её кто-то выполнял.
        res = _plan(_snap(REQUEST_STATUS_COMPLETED, returned=True,
                          executor=EXECUTOR_ID),
                    Action.MANAGER_RETURN_TO_WORK, MANAGER, {"reason": "доделать"})
        f = _patch_fields(res)
        assert res.new_canon_status == REQUEST_STATUS_IN_PROGRESS
        assert f["status"] == (Op.SET, REQUEST_STATUS_IN_PROGRESS)
        assert f["is_returned"] == (Op.SET, False)

    def test_force_accept_from_returned(self):
        res = _plan(_snap(REQUEST_STATUS_COMPLETED, returned=True),
                    Action.MANAGER_FORCE_ACCEPT, MANAGER)
        assert res.new_canon_status == REQUEST_STATUS_APPROVED

    def test_system_dispatch_assign(self):
        res = plan_transition(
            _snap(REQUEST_STATUS_NEW),
            ActionCommand("c", Action.SYSTEM_DISPATCH_ASSIGN, {"executor_id": 7}),
            DISPATCHER, SYSTEM_PRINCIPAL, NOW)
        f = _patch_fields(res)
        assert f["status"] == (Op.SET, REQUEST_STATUS_IN_PROGRESS)
        assert f["executor_id"] == (Op.SET, 7)
        assert any(d.kind == "create_assignment" for d in res.domain_ops)
        audit = [e for e in res.events if e.kind == "audit"][0]
        assert audit.data["principal_kind"] == "system"
        assert audit.data["principal_id"] == "dispatcher"

    def test_manager_assign_empty_payload_rejected(self):
        # Инвариант «В работе ⟺ есть исполнитель»: «менеджер взял заявку, а
        # исполнителя выберет потом» — это ровно ничья заявка. Раньше пустой
        # payload давал чистый переход Новая→В работе без назначения.
        with pytest.raises(PayloadInvalid):
            _plan(_snap(REQUEST_STATUS_NEW), Action.MANAGER_ASSIGN, MANAGER)

    def test_manager_assign_with_executor_creates_assignment(self):
        # С executor_id ⇒ полное назначение (assigned_* + create_assignment).
        res = _plan(_snap(REQUEST_STATUS_NEW), Action.MANAGER_ASSIGN,
                    MANAGER, {"executor_id": EXECUTOR_ID})
        f = _patch_fields(res)
        assert f["executor_id"] == (Op.SET, EXECUTOR_ID)
        assert f["assigned_at"][0] == Op.SET_NOW
        assert f["assigned_by"][0] == Op.SET_ACTOR
        assert any(d.kind == "create_assignment" for d in res.domain_ops)

    def test_cancel_cancels_assignments(self):
        res = _plan(_snap(REQUEST_STATUS_IN_PROGRESS), Action.CANCEL,
                    MANAGER, {"reason": "дубль"})
        assert any(d.kind == "cancel_active_assignments" for d in res.domain_ops)

    def test_executor_complete_full_cycle_after_return(self):
        """repeatable: повторный EXECUTOR_COMPLETE легитимен после возврата
        (Возвращена →[manager]→ В работе →[executor]→ Выполнена)."""
        snap = _snap(REQUEST_STATUS_IN_PROGRESS, returned=False,
                     assignment=EXECUTOR_ID, shift=True)
        res = _plan(snap, Action.EXECUTOR_COMPLETE, EXECUTOR,
                    {"completion_report": "готово v2"},
                    principal=PrincipalRef("user", EXECUTOR_ID, "telegram"))
        assert res.new_canon_status == REQUEST_STATUS_EXECUTED
        # Аналитика: момент сдачи работы исполнителем (перезаписывается
        # при повторном выполнении после возврата).
        assert _patch_fields(res)["executed_at"] == (Op.SET_NOW, None)

    def test_executed_at_only_on_complete(self):
        """executed_at ставят только EXECUTOR_/MANAGER_COMPLETE — приёмка и
        возврат его не трогают (иначе «время работы» съедет на приёмку)."""
        res = _plan(_snap(REQUEST_STATUS_COMPLETED), Action.APPLICANT_ACCEPT,
                    OWNER, {"rating": 5},
                    principal=PrincipalRef("user", OWNER_ID, "telegram"))
        assert "executed_at" not in _patch_fields(res)
        res = _plan(_snap(REQUEST_STATUS_EXECUTED), Action.MANAGER_CONFIRM,
                    MANAGER, {})
        assert "executed_at" not in _patch_fields(res)


# ===========================================================================
# Авторизация: негативные
# ===========================================================================

class TestAuthorizationNegatives:
    def test_stranger_cannot_accept(self):
        with pytest.raises(NotAuthorized):
            _plan(_snap(REQUEST_STATUS_COMPLETED), Action.APPLICANT_ACCEPT,
                  STRANGER, {"rating": 5})

    def test_neighbor_cannot_return(self):
        with pytest.raises(NotAuthorized):
            _plan(_snap(REQUEST_STATUS_COMPLETED), Action.APPLICANT_RETURN,
                  NEIGHBOR, {"return_reason": "x"})

    def test_executor_without_shift_can_complete_but_not_purchase(self):
        snap = _snap(REQUEST_STATUS_IN_PROGRESS, assignment=EXECUTOR_ID, shift=False)
        _plan(snap, Action.EXECUTOR_COMPLETE, EXECUTOR)
        with pytest.raises(NotAuthorized):
            _plan(snap, Action.EXECUTOR_PURCHASE, EXECUTOR, {"requested_materials": "кран"})

    def test_unassigned_executor_cannot_complete(self):
        snap = _snap(REQUEST_STATUS_IN_PROGRESS, assignment=999, shift=True)
        with pytest.raises(NotAuthorized):
            _plan(snap, Action.EXECUTOR_COMPLETE, EXECUTOR)

    def test_system_cannot_do_user_action(self):
        with pytest.raises(NotAuthorized):
            plan_transition(
                _snap(REQUEST_STATUS_NEW),
                ActionCommand("c", Action.CANCEL, {"reason": "x"}),
                DISPATCHER, SYSTEM_PRINCIPAL, NOW)

    def test_applicant_cannot_cancel_in_progress(self):
        """Owner-applicant отменяет только из «Новая»."""
        with pytest.raises(NotAuthorized):
            _plan(_snap(REQUEST_STATUS_IN_PROGRESS), Action.CANCEL,
                  OWNER, {"reason": "передумал"})

    def test_wrong_state_is_invalid_transition(self):
        with pytest.raises(InvalidTransition):
            _plan(_snap(REQUEST_STATUS_NEW), Action.MANAGER_CONFIRM, MANAGER)


# ===========================================================================
# Payload-валидация
# ===========================================================================

class TestPayload:
    def test_missing_required(self):
        with pytest.raises(PayloadInvalid):
            _plan(_snap(REQUEST_STATUS_COMPLETED), Action.APPLICANT_ACCEPT,
                  OWNER, {})

    def test_wrong_type(self):
        with pytest.raises(PayloadInvalid):
            _plan(_snap(REQUEST_STATUS_COMPLETED), Action.APPLICANT_ACCEPT,
                  OWNER, {"rating": "five"})

    def test_unexpected_field(self):
        with pytest.raises(PayloadInvalid):
            _plan(_snap(REQUEST_STATUS_COMPLETED), Action.APPLICANT_ACCEPT,
                  OWNER, {"rating": 5, "manager_confirmed": True})


# ===========================================================================
# repeat_policy
# ===========================================================================

class TestRepeat:
    def test_confirm_repeat_is_noop(self):
        """MANAGER_CONFIRM на уже-Исполнено (любая кодировка) → no-op без событий."""
        snap = _snap(REQUEST_STATUS_EXECUTED, confirmed=True)  # канон Исполнено
        res = check_repeat(snap, ActionCommand("c", Action.MANAGER_CONFIRM, {}),
                           MANAGER)
        assert res is not None and res.no_op
        assert res.patch == () and res.events == ()

    def test_confirm_repeat_with_different_payload_conflicts(self):
        snap = _snap(REQUEST_STATUS_EXECUTED, confirmed=True)
        with pytest.raises(RepeatConflict):
            check_repeat(snap, ActionCommand(
                "c", Action.MANAGER_CONFIRM,
                {"confirmation_notes": "другие заметки"}), MANAGER)

    def test_accept_repeat_rejected(self):
        snap = _snap(REQUEST_STATUS_APPROVED)
        with pytest.raises(RepeatRejected):
            check_repeat(snap, ActionCommand(
                "c", Action.APPLICANT_ACCEPT, {"rating": 5}), OWNER)

    def test_not_a_repeat_returns_none(self):
        snap = _snap(REQUEST_STATUS_EXECUTED)  # canon = from, не to
        assert check_repeat(
            snap, ActionCommand("c", Action.MANAGER_CONFIRM, {}), MANAGER) is None


# ===========================================================================
# resolve_command — status-based вход
# ===========================================================================

class TestResolveCommand:
    def test_accept_target_owner_maps_to_applicant_accept(self):
        cmd = resolve_command(
            _snap(REQUEST_STATUS_COMPLETED), OWNER,
            LegacyStatusIntent("c", REQUEST_STATUS_APPROVED, {"rating": 5}))
        assert cmd.action == Action.APPLICANT_ACCEPT

    def test_accept_target_manager_maps_to_force_accept(self):
        cmd = resolve_command(
            _snap(REQUEST_STATUS_COMPLETED), MANAGER,
            LegacyStatusIntent("c", REQUEST_STATUS_APPROVED))
        assert cmd.action == Action.MANAGER_FORCE_ACCEPT

    def test_accept_manager_owner_without_rating_maps_to_force_accept(self):
        """Регрессия: владелец-И-менеджер «принимает за заявителя» без rating.
        Раньше user-приоритет выбирал APPLICANT_ACCEPT → PayloadInvalid
        'missing required rating'. Теперь без rating → MANAGER_FORCE_ACCEPT."""
        mgr_owner = _user(OWNER_ID, "applicant", "manager")
        cmd = resolve_command(
            _snap(REQUEST_STATUS_COMPLETED), mgr_owner,
            LegacyStatusIntent("c", REQUEST_STATUS_APPROVED))
        assert cmd.action == Action.MANAGER_FORCE_ACCEPT

    def test_accept_manager_owner_with_rating_maps_to_applicant_accept(self):
        """С rating владелец-менеджер всё ещё оценивает (APPLICANT_ACCEPT)."""
        mgr_owner = _user(OWNER_ID, "applicant", "manager")
        cmd = resolve_command(
            _snap(REQUEST_STATUS_COMPLETED), mgr_owner,
            LegacyStatusIntent("c", REQUEST_STATUS_APPROVED, {"rating": 5}))
        assert cmd.action == Action.APPLICANT_ACCEPT

    def test_returned_target_owner_maps_to_applicant_return(self):
        """Возврат заявителем: «Исполнено» + target «Возвращена» → APPLICANT_RETURN.

        Регрессия прод-бага: TWA-приёмка просила target «В работе» — ребро, снятое
        у заявителя (это MANAGER_RETURN_TO_WORK), и падала с «no action maps
        'Исполнено' -> 'В работе' for this actor».
        """
        # REQUEST_STATUS_COMPLETED — это канон «Исполнено» (менеджер подтвердил),
        # а REQUEST_STATUS_EXECUTED — «Выполнена». Возврат заявителем идёт
        # именно из «Исполнено».
        cmd = resolve_command(
            _snap(REQUEST_STATUS_COMPLETED), OWNER,
            LegacyStatusIntent("c", STATUS_RETURNED,
                               {"return_reason": "лифт снова встал"}))
        assert cmd.action == Action.APPLICANT_RETURN

    def test_in_progress_target_owner_has_no_action(self):
        """Тот самый снятый переход: у заявителя нет ребра «Исполнено» → «В работе»."""
        with pytest.raises(InvalidTransition):
            resolve_command(
                _snap(REQUEST_STATUS_COMPLETED), OWNER,
                LegacyStatusIntent("c", REQUEST_STATUS_IN_PROGRESS))

    def test_in_progress_target_from_new_is_assign(self):
        cmd = resolve_command(
            _snap(REQUEST_STATUS_NEW), MANAGER,
            LegacyStatusIntent("c", REQUEST_STATUS_IN_PROGRESS))
        assert cmd.action == Action.MANAGER_ASSIGN

    def test_in_progress_target_from_executed_is_return_to_work(self):
        cmd = resolve_command(
            _snap(REQUEST_STATUS_EXECUTED), MANAGER,
            LegacyStatusIntent("c", REQUEST_STATUS_IN_PROGRESS, {"reason": "r"}))
        assert cmd.action == Action.MANAGER_RETURN_TO_WORK

    def test_unmapped_target_raises(self):
        with pytest.raises(InvalidTransition):
            resolve_command(
                _snap(REQUEST_STATUS_NEW), OWNER,
                LegacyStatusIntent("c", REQUEST_STATUS_EXECUTED))


# ===========================================================================
# EXECUTOR_CLAIM — взятие group-заявки из пула (PR-1)
# ===========================================================================

PLUMBER = _user(EXECUTOR_ID, "executor", specializations={"plumber"})
PLUMBER_PRINCIPAL = PrincipalRef(kind="user", user_id=EXECUTOR_ID, source="telegram")


def _group_snap(*, group="plumber", unclaimed=True, shift=True, executor=None):
    """Заявка «В работе» с активным group-назначением (executor_id NULL)."""
    return _snap(
        REQUEST_STATUS_IN_PROGRESS, shift=shift, assignment=executor,
        assignment_type="group", assignment_group=group, unclaimed=unclaimed)


class TestExecutorClaim:
    def test_claim_allowed_on_shift_matching_spec_unclaimed(self):
        assert Action.EXECUTOR_CLAIM in allowed_actions(_group_snap(), PLUMBER)

    def test_claim_patch_converts_group_to_individual(self):
        res = _plan(_group_snap(), Action.EXECUTOR_CLAIM, PLUMBER,
                    principal=PLUMBER_PRINCIPAL)
        f = _patch_fields(res)
        assert f["status"] == (Op.SET, REQUEST_STATUS_IN_PROGRESS)
        assert f["executor_id"] == (Op.SET_ACTOR, None)
        assert f["assignment_type"] == (Op.SET, "individual")
        assert f["assigned_at"][0] == Op.SET_NOW
        assert f["assigned_group"] == (Op.CLEAR, None)
        assert any(d.kind == "claim_group_assignment" for d in res.domain_ops)

    def test_claim_denied_without_shift(self):
        assert Action.EXECUTOR_CLAIM not in allowed_actions(
            _group_snap(shift=False), PLUMBER)

    def test_claim_denied_wrong_spec(self):
        assert Action.EXECUTOR_CLAIM not in allowed_actions(
            _group_snap(group="electric"), PLUMBER)

    def test_claim_denied_individual_assignment(self):
        snap = _snap(REQUEST_STATUS_IN_PROGRESS, shift=True,
                     assignment_type="individual", unclaimed=False)
        assert Action.EXECUTOR_CLAIM not in allowed_actions(snap, PLUMBER)

    def test_claim_denied_already_claimed(self):
        snap = _group_snap(unclaimed=False, executor=99)
        assert Action.EXECUTOR_CLAIM not in allowed_actions(snap, PLUMBER)

    def test_claim_denied_wrong_status(self):
        # «Новая» теперь ЛЕГАЛЬНЫЙ исходный статус (групповое назначение не
        # двигает статус), поэтому «неверный» — терминальный.
        snap = _snap(REQUEST_STATUS_COMPLETED, shift=True, assignment_type="group",
                     assignment_group="plumber", unclaimed=True)
        assert Action.EXECUTOR_CLAIM not in allowed_actions(snap, PLUMBER)

    def test_claim_allowed_from_new(self):
        snap = _snap(REQUEST_STATUS_NEW, shift=True, assignment_type="group",
                     assignment_group="plumber", unclaimed=True)
        assert Action.EXECUTOR_CLAIM in allowed_actions(snap, PLUMBER)

    def test_claim_denied_for_manager(self):
        assert Action.EXECUTOR_CLAIM not in allowed_actions(_group_snap(), MANAGER)

    def test_claim_not_authorized_raises(self):
        with pytest.raises(NotAuthorized):
            _plan(_group_snap(shift=False), Action.EXECUTOR_CLAIM, PLUMBER,
                  principal=PLUMBER_PRINCIPAL)

    def test_claim_payload_rejects_extra_fields(self):
        with pytest.raises(PayloadInvalid):
            _plan(_group_snap(), Action.EXECUTOR_CLAIM, PLUMBER,
                  {"executor_id": 7}, principal=PLUMBER_PRINCIPAL)

    def test_legacy_in_progress_intent_does_not_resolve_to_claim(self):
        with pytest.raises(InvalidTransition):
            resolve_command(
                _group_snap(), PLUMBER,
                LegacyStatusIntent("c", REQUEST_STATUS_IN_PROGRESS))


# ===========================================================================
# SYSTEM_AUTO_PROMOTE — авто-менеджер повышает group→individual (auto-manager
# phase1, task 2). Race-guard: authorize=_system_can_promote должен ловить
# ситуацию «менеджер успел переназначить между read планировщика и его write».
# ===========================================================================

AUTO_MANAGER = ActorContext(kind="system", user_id=None, system_actor="auto_manager")
AUTO_MANAGER_PRINCIPAL = PrincipalRef(kind="system", user_id=None,
                                      source="scheduler",
                                      system_actor="auto_manager")


class TestSystemAutoPromote:
    def test_capability_includes_promote_and_dispatch(self):
        """auto_manager видит SYSTEM_AUTO_PROMOTE на group-заявке «В работе»
        и SYSTEM_DISPATCH_ASSIGN на «Новая» (резидуальный случай, wiring-only
        в этой задаче — использование за пределами объёма)."""
        assert allowed_actions(_group_snap(), AUTO_MANAGER) == \
            {Action.SYSTEM_AUTO_PROMOTE}
        assert allowed_actions(_snap(REQUEST_STATUS_NEW), AUTO_MANAGER) == \
            {Action.SYSTEM_DISPATCH_ASSIGN, Action.ASSIGN_GROUP}

    def test_dispatcher_cannot_auto_promote(self):
        """capability-разделение: dispatcher НЕ имеет SYSTEM_AUTO_PROMOTE."""
        assert Action.SYSTEM_AUTO_PROMOTE not in \
            allowed_actions(_group_snap(), DISPATCHER)

    def test_happy_path_promotes_group_to_individual(self):
        res = plan_transition(
            _group_snap(), ActionCommand(
                "c", Action.SYSTEM_AUTO_PROMOTE, {"executor_id": EXECUTOR_ID}),
            AUTO_MANAGER, AUTO_MANAGER_PRINCIPAL, NOW)
        f = _patch_fields(res)
        assert res.new_canon_status == REQUEST_STATUS_IN_PROGRESS
        assert f["executor_id"] == (Op.SET, EXECUTOR_ID)   # Op.SET, НЕ SET_ACTOR
        assert f["assignment_type"] == (Op.SET, "individual")
        assert f["assigned_group"] == (Op.CLEAR, None)
        assert f["assigned_at"][0] == Op.SET_NOW
        assert any(d.kind == "promote_group_assignment"
                   and d.data["executor_id"] == EXECUTOR_ID
                   for d in res.domain_ops)

    def test_race_rejected_when_assignment_already_claimed(self):
        """Регрессия race-condition: между read авто-менеджера и его write
        group-назначение уже забрано (unclaimed=False, executor_id=99 на
        assignment) — SYSTEM_AUTO_PROMOTE отклоняется как NotAuthorized."""
        snap = _group_snap(unclaimed=False, executor=99)
        with pytest.raises(NotAuthorized):
            plan_transition(
                snap, ActionCommand(
                    "c", Action.SYSTEM_AUTO_PROMOTE, {"executor_id": EXECUTOR_ID}),
                AUTO_MANAGER, AUTO_MANAGER_PRINCIPAL, NOW)

    def test_race_rejected_when_manager_already_assigned_individual(self):
        """Та же гонка с другой стороны: менеджер успел переназначить заявку
        на конкретного исполнителя (request.executor_id уже не None,
        assignment_type=individual) — авто-менеджер не должен перезаписать
        менеджерское назначение."""
        snap = _snap(REQUEST_STATUS_IN_PROGRESS, executor=EXECUTOR_ID,
                     assignment_type="individual", unclaimed=False)
        with pytest.raises(NotAuthorized):
            plan_transition(
                snap, ActionCommand(
                    "c", Action.SYSTEM_AUTO_PROMOTE, {"executor_id": 77}),
                AUTO_MANAGER, AUTO_MANAGER_PRINCIPAL, NOW)

    def test_not_authorized_for_user_actor(self):
        with pytest.raises(NotAuthorized):
            plan_transition(
                _group_snap(), ActionCommand(
                    "c", Action.SYSTEM_AUTO_PROMOTE, {"executor_id": EXECUTOR_ID}),
                MANAGER, USER_PRINCIPAL, NOW)

    def test_missing_executor_id_payload_invalid(self):
        with pytest.raises(PayloadInvalid):
            plan_transition(
                _group_snap(), ActionCommand("c", Action.SYSTEM_AUTO_PROMOTE, {}),
                AUTO_MANAGER, AUTO_MANAGER_PRINCIPAL, NOW)

    def test_legacy_in_progress_intent_does_not_resolve_to_auto_promote(self):
        """_STATUS_RESOLVE_EXCLUDE: same-canon В работе→В работе status-based
        вход не должен резолвиться в system-only действие."""
        with pytest.raises(InvalidTransition):
            resolve_command(
                _group_snap(), AUTO_MANAGER,
                LegacyStatusIntent("c", REQUEST_STATUS_IN_PROGRESS))


# ===========================================================================
# MANAGER_ASSIGN — переназначение из «В работе» + симметрия legacy-полей (PR-1)
# ===========================================================================

class TestManagerReassign:
    def test_manager_assign_from_in_progress_allowed(self):
        snap = _snap(REQUEST_STATUS_IN_PROGRESS, assignment_type="group",
                     assignment_group="plumber", unclaimed=True)
        assert Action.MANAGER_ASSIGN in allowed_actions(snap, MANAGER)

    def test_assign_executor_sets_individual_and_clears_group(self):
        res = _plan(_snap(REQUEST_STATUS_NEW), Action.MANAGER_ASSIGN,
                    MANAGER, {"executor_id": EXECUTOR_ID})
        f = _patch_fields(res)
        assert f["executor_id"] == (Op.SET, EXECUTOR_ID)
        assert f["assignment_type"] == (Op.SET, "individual")
        assert f["assigned_group"] == (Op.CLEAR, None)

    def test_assign_group_clears_executor(self):
        snap = _snap(REQUEST_STATUS_IN_PROGRESS, executor=EXECUTOR_ID,
                     assignment_type="individual")
        # Из «В работе» адресовать группе нельзя: это сняло бы исполнителя и
        # оставило заявку «В работе» ничьей. ASSIGN_GROUP разрешён из «Новой».
        with pytest.raises(InvalidTransition):
            _plan(snap, Action.ASSIGN_GROUP, MANAGER, {"group": "plumber"})

    def test_reassign_from_in_progress_emits_create_assignment(self):
        # Инвариант «1 active» обеспечивает раннер (create_assignment сам
        # отменяет прошлое active-назначение перед вставкой) — см. runner-тест.
        snap = _snap(REQUEST_STATUS_IN_PROGRESS, assignment_type="group",
                     assignment_group="plumber", unclaimed=True)
        res = _plan(snap, Action.MANAGER_ASSIGN, MANAGER,
                    {"executor_id": EXECUTOR_ID})
        assert [d.kind for d in res.domain_ops] == ["create_assignment"]

    def test_assign_group_from_new_emits_create_assignment(self):
        res = _plan(_snap(REQUEST_STATUS_NEW), Action.ASSIGN_GROUP,
                    MANAGER, {"group": "plumber"})
        assert [d.kind for d in res.domain_ops] == ["create_assignment"]

    def test_assign_both_group_and_executor_invalid(self):
        # Теперь это ловит сама схема: у MANAGER_ASSIGN `group` — unexpected
        # field (группа переехала в ASSIGN_GROUP).
        with pytest.raises(PayloadInvalid):
            _plan(_snap(REQUEST_STATUS_NEW), Action.MANAGER_ASSIGN, MANAGER,
                  {"group": "plumber", "executor_id": EXECUTOR_ID})

    def test_dispatch_both_group_and_executor_invalid(self):
        with pytest.raises(PayloadInvalid):
            plan_transition(
                _snap(REQUEST_STATUS_NEW),
                ActionCommand("c", Action.SYSTEM_DISPATCH_ASSIGN,
                              {"group": "plumber", "executor_id": 7}),
                DISPATCHER, SYSTEM_PRINCIPAL, NOW)

    def test_assign_empty_payload_rejected(self):
        # Дубль по смыслу с TestPlanTransition, оставлен рядом с остальными
        # тестами переназначения: инвариант «В работе ⟺ есть исполнитель».
        with pytest.raises(PayloadInvalid):
            _plan(_snap(REQUEST_STATUS_NEW), Action.MANAGER_ASSIGN, MANAGER)


# ===========================================================================
# validate_edits
# ===========================================================================

class TestValidateEdits:
    def test_terminal_frozen(self):
        from uk_management_bot.utils.request_workflow import EditForbidden
        with pytest.raises(EditForbidden):
            validate_edits(_state(REQUEST_STATUS_APPROVED), {"urgency": "high"})

    def test_active_editable(self):
        validate_edits(_state(REQUEST_STATUS_IN_PROGRESS), {"urgency": "high"})

    def test_composite_completed_not_terminal(self):
        validate_edits(_state(REQUEST_STATUS_EXECUTED, confirmed=True),
                       {"urgency": "high"})

    def test_workflow_field_not_editable(self):
        from uk_management_bot.utils.request_workflow import EditForbidden
        with pytest.raises(EditForbidden):
            validate_edits(_state(REQUEST_STATUS_NEW), {"manager_confirmed": True})


# ===========================================================================
# Согласованность с HF-0
# ===========================================================================

class TestHF0Consistency:
    @pytest.mark.parametrize("status,confirmed,returned", [
        (REQUEST_STATUS_COMPLETED, False, False),
        (REQUEST_STATUS_COMPLETED, False, True),
        (REQUEST_STATUS_EXECUTED, True, False),
        (REQUEST_STATUS_EXECUTED, False, False),
        (REQUEST_STATUS_IN_PROGRESS, False, False),
        (REQUEST_STATUS_APPROVED, False, False),
    ])
    def test_awaiting_applicant_equals_canon_completed(self, status, confirmed,
                                                       returned):
        """HF-0 is_awaiting_applicant ≡ (канон-статус == Исполнено)."""
        from uk_management_bot.utils.workflow_predicates import is_awaiting_applicant

        st = _state(status, confirmed=confirmed, returned=returned)
        obj = SimpleNamespace(status=status, manager_confirmed=confirmed,
                              is_returned=returned)
        assert is_awaiting_applicant(obj) == \
            (normalize_status(st) == REQUEST_STATUS_COMPLETED)


# ===========================================================================
# Инварианты action-table
# ===========================================================================

class TestActionTableInvariants:
    def test_every_action_has_schema_and_spec(self):
        assert set(ACTION_TABLE) == set(Action)
        from uk_management_bot.utils.request_workflow import PAYLOAD_SCHEMAS
        assert set(PAYLOAD_SCHEMAS) == set(Action)

    def test_no_transitions_out_of_terminal(self):
        # Единственное исключение — ADMIN_RESTORE: суперадмин возвращает
        # ОТМЕНЁННУЮ заявку в работу (решение владельца 2026-11-23). Из
        # «Принято» выхода нет по-прежнему.
        for action, spec in ACTION_TABLE.items():
            terminal = {REQUEST_STATUS_APPROVED, REQUEST_STATUS_CANCELLED}
            if action is Action.ADMIN_RESTORE:
                assert spec.from_statuses == {REQUEST_STATUS_CANCELLED}
                continue
            assert not (spec.from_statuses & terminal), action

    def test_returned_handled_only_by_manager_actions(self):
        handlers = {a for a, s in ACTION_TABLE.items()
                    if STATUS_RETURNED in s.from_statuses}
        assert handlers == {Action.MANAGER_RETURN_TO_WORK,
                            Action.MANAGER_FORCE_ACCEPT, Action.CANCEL,
                            # ярлык, статус не трогает — тоже менеджерское
                            Action.MANAGER_CHANGE_CATEGORY}


# ═══════════════════════════════════════════════════════════════════════════
# MANAGER_CHANGE_CATEGORY — смена категории заявки менеджером (план 2026-09-03)
# ═══════════════════════════════════════════════════════════════════════════

from dataclasses import replace as _replace  # noqa: E402

from uk_management_bot.utils.constants import (  # noqa: E402
    REQUEST_STATUS_CLARIFICATION,
    REQUEST_STATUS_PURCHASE,
)
from uk_management_bot.utils.request_workflow.types import (  # noqa: E402
    SAME_STATUS,
    DomainOp,
    EditForbidden,
)


def _cat_snap(status, category, **kw):
    snap = _snap(status, **kw)
    return _replace(snap, request=_replace(snap.request, category=category))


def _change(snap, category, actor=MANAGER):
    return _plan(snap, Action.MANAGER_CHANGE_CATEGORY, actor, {"category": category})


class TestManagerChangeCategorySpec:
    def test_spec_keeps_status_and_requires_manager(self):
        spec = ACTION_TABLE[Action.MANAGER_CHANGE_CATEGORY]
        assert spec.to_status == SAME_STATUS
        assert spec.from_statuses == frozenset(
            s for s in ACTION_TABLE[Action.CANCEL].from_statuses)  # все нетерминальные
        assert not is_terminal(SAME_STATUS)

    @pytest.mark.parametrize("status", [
        REQUEST_STATUS_NEW, REQUEST_STATUS_IN_PROGRESS, REQUEST_STATUS_PURCHASE,
        REQUEST_STATUS_CLARIFICATION, REQUEST_STATUS_EXECUTED,
        REQUEST_STATUS_COMPLETED, STATUS_RETURNED,
    ])
    def test_allowed_from_every_non_terminal_status(self, status):
        snap = _cat_snap(status, "electricity", executor=EXECUTOR_ID)
        res = _change(snap, "plumbing")
        assert not res.no_op
        assert res.new_canon_status == status
        # статус в patch НЕ трогаем — status_version не бампается
        assert "status" not in _patch_fields(res)
        assert _patch_fields(res)["category"] == (Op.SET, "plumbing")

    @pytest.mark.parametrize("status", [REQUEST_STATUS_APPROVED, REQUEST_STATUS_CANCELLED])
    def test_terminal_is_invalid_transition(self, status):
        with pytest.raises(InvalidTransition):
            _change(_cat_snap(status, "electricity"), "plumbing")

    @pytest.mark.parametrize("actor", [OWNER, EXECUTOR, DISPATCHER])
    def test_non_manager_is_not_authorized(self, actor):
        snap = _cat_snap(REQUEST_STATUS_NEW, "electricity")
        with pytest.raises((NotAuthorized, InvalidTransition)):
            _change(snap, "plumbing", actor=actor)

    def test_unknown_category_is_payload_invalid(self):
        with pytest.raises(PayloadInvalid):
            _change(_cat_snap(REQUEST_STATUS_NEW, "electricity"), "nope-xyz")

    def test_blank_category_is_payload_invalid(self):
        with pytest.raises(PayloadInvalid):
            _change(_cat_snap(REQUEST_STATUS_NEW, "electricity"), "   ")

    def test_not_reachable_through_status_intent(self):
        """Status-based вход никогда не резолвится в смену категории."""
        snap = _cat_snap(REQUEST_STATUS_IN_PROGRESS, "electricity", executor=EXECUTOR_ID)
        cmd = resolve_command(snap, MANAGER, LegacyStatusIntent(
            "c", REQUEST_STATUS_IN_PROGRESS, {"executor_id": 9}))
        assert cmd.action is not Action.MANAGER_CHANGE_CATEGORY

    def test_category_is_no_longer_a_plain_edit(self):
        with pytest.raises(EditForbidden):
            validate_edits(_state(REQUEST_STATUS_NEW), {"category": "plumbing"})


class TestManagerChangeCategoryNoOp:
    def test_same_category_is_no_op_without_events(self):
        res = _change(_cat_snap(REQUEST_STATUS_NEW, "plumbing"), "plumbing")
        assert res.no_op and res.patch == () and res.events == () and res.domain_ops == ()

    def test_legacy_label_equivalent_is_no_op_and_not_rewritten(self):
        """В БД «Сантехника»; менеджер выбирает plumbing — то же самое.
        Строка в БД остаётся как была (no-op без patch)."""
        res = _change(_cat_snap(REQUEST_STATUS_NEW, "Сантехника"), "plumbing")
        assert res.no_op and res.patch == ()


class TestManagerChangeCategoryAssignment:
    def test_new_with_group_and_spec_changed_clears_group(self):
        snap = _cat_snap(REQUEST_STATUS_NEW, "electricity",
                         assignment_type="group", assignment_group="electrician")
        res = _change(snap, "plumbing")
        fields = _patch_fields(res)
        assert fields["assigned_group"] == (Op.CLEAR, None)
        assert fields["assignment_type"] == (Op.CLEAR, None)
        assert DomainOp("cancel_active_assignments") in res.domain_ops

    def test_new_with_group_same_spec_keeps_group(self):
        # internet и electricity → одна специализация electrician
        snap = _cat_snap(REQUEST_STATUS_NEW, "electricity",
                         assignment_type="group", assignment_group="electrician")
        res = _change(snap, "internet")
        assert "assigned_group" not in _patch_fields(res)
        assert all(d.kind != "cancel_active_assignments" for d in res.domain_ops)

    def test_legacy_label_old_value_compares_by_specialization(self):
        # «Интернет» → electrician; electricity → electrician: спец не менялась
        snap = _cat_snap(REQUEST_STATUS_NEW, "Интернет",
                         assignment_type="group", assignment_group="electrician")
        res = _change(snap, "electricity")
        assert not res.no_op
        assert all(d.kind != "cancel_active_assignments" for d in res.domain_ops)

    def test_in_progress_keeps_executor_and_assignment(self):
        snap = _cat_snap(REQUEST_STATUS_IN_PROGRESS, "electricity",
                         executor=EXECUTOR_ID, assignment=EXECUTOR_ID,
                         assignment_type="individual")
        res = _change(snap, "plumbing")
        fields = _patch_fields(res)
        assert "executor_id" not in fields and "assigned_group" not in fields
        assert all(d.kind != "cancel_active_assignments" for d in res.domain_ops)

    def test_in_progress_legacy_without_executor_is_still_allowed(self):
        """Инвариант «В работе ⟺ исполнитель» здесь не применяется: статус не
        меняется, а legacy-заявка без исполнителя должна допускать правку."""
        res = _change(_cat_snap(REQUEST_STATUS_IN_PROGRESS, "electricity"), "plumbing")
        assert not res.no_op


class TestManagerChangeCategoryEvents:
    def _events(self, res, kind):
        return [e for e in res.events if e.kind == kind]

    def test_comment_and_audit_carry_old_and_new(self):
        res = _change(_cat_snap(REQUEST_STATUS_NEW, "electricity"), "plumbing")
        comments = [d for d in res.domain_ops if d.kind == "add_comment"]
        assert len(comments) == 1
        assert comments[0].data["comment_type"] == "category_change"
        assert comments[0].data["text"] == "Категория: Электрика → Сантехника"
        audit = self._events(res, "audit")
        assert len(audit) == 1
        assert audit[0].data["action"] == Action.MANAGER_CHANGE_CATEGORY.value
        assert audit[0].data["audit_action"] == "request_category_changed"
        assert audit[0].data["old_category"] == "electricity"
        assert audit[0].data["new_category"] == "plumbing"
        assert audit[0].data["payload"] == {"category": "plumbing"}

    def test_no_webhook_and_no_realtime(self):
        res = _change(_cat_snap(REQUEST_STATUS_IN_PROGRESS, "electricity",
                                executor=EXECUTOR_ID), "plumbing")
        assert self._events(res, "webhook") == []
        assert self._events(res, "realtime") == []

    def test_notify_only_in_progress_with_executor_and_spec_changed(self):
        with_exec = _change(_cat_snap(REQUEST_STATUS_IN_PROGRESS, "electricity",
                                      executor=EXECUTOR_ID), "plumbing")
        assert [e.data["action"] for e in self._events(with_exec, "notify")] == [
            Action.MANAGER_CHANGE_CATEGORY.value]
        same_spec = _change(_cat_snap(REQUEST_STATUS_IN_PROGRESS, "electricity",
                                      executor=EXECUTOR_ID), "internet")
        assert self._events(same_spec, "notify") == []
        no_exec = _change(_cat_snap(REQUEST_STATUS_NEW, "electricity"), "plumbing")
        assert self._events(no_exec, "notify") == []
        purchase = _change(_cat_snap(REQUEST_STATUS_PURCHASE, "electricity",
                                     executor=EXECUTOR_ID), "plumbing")
        assert self._events(purchase, "notify") == []


# ─────────────── ИИ-менеджер: системный актор ai_manager (фаза 1) ───────────────

AI_MANAGER = ActorContext(kind="system", user_id=None, system_actor="ai_manager")


def test_ai_manager_capabilities_on_new_request():
    """Триаж: уточнение, смена категории, назначение дежурному/группе.
    Отмена, закрытие, возврат в работу — вне allowlist даже при баге пакета."""
    allowed = allowed_actions(_cat_snap(REQUEST_STATUS_NEW, "plumbing"), AI_MANAGER)
    assert {Action.CLARIFY_REQUEST, Action.MANAGER_CHANGE_CATEGORY,
            Action.SYSTEM_DISPATCH_ASSIGN, Action.ASSIGN_GROUP} <= allowed
    assert Action.CANCEL not in allowed
    assert Action.MANAGER_ASSIGN not in allowed


def test_ai_manager_cannot_complete_or_return():
    allowed = allowed_actions(_snap(REQUEST_STATUS_IN_PROGRESS, executor=EXECUTOR_ID), AI_MANAGER)
    assert Action.MANAGER_COMPLETE not in allowed
    assert Action.CANCEL not in allowed
    executed = allowed_actions(_snap(REQUEST_STATUS_EXECUTED, executor=EXECUTOR_ID), AI_MANAGER)
    assert Action.MANAGER_RETURN_TO_WORK not in executed
    assert Action.MANAGER_CONFIRM not in executed


def test_widened_authorize_does_not_leak_to_other_system_actors():
    """Расширение authorize у CLARIFY/CHANGE_CATEGORY до `kind == "system"`
    гейтится capability-allowlist по имени актора: dispatcher/auto_manager
    их по-прежнему не получают."""
    snap = _cat_snap(REQUEST_STATUS_NEW, "plumbing")
    for actor in (DISPATCHER, AUTO_MANAGER, UNKNOWN_SYSTEM):
        allowed = allowed_actions(snap, actor)
        assert Action.CLARIFY_REQUEST not in allowed, actor.system_actor
        assert Action.MANAGER_CHANGE_CATEGORY not in allowed, actor.system_actor


def test_ai_manager_clarify_plans_notes_append_and_audit_question():
    result = _plan(
        _cat_snap(REQUEST_STATUS_NEW, "plumbing"), Action.CLARIFY_REQUEST, AI_MANAGER,
        payload={"notes": "Уточнение: где именно течёт?", "question": "где именно течёт?"},
        principal=PrincipalRef(kind="system", user_id=None, source="ai_manager",
                               system_actor="ai_manager"),
    )
    fields = _patch_fields(result)
    assert fields["notes"] == (Op.APPEND, "Уточнение: где именно течёт?")


# ─────────────── ИИ-менеджер фаза 2: SYSTEM_REASSIGN + MANAGER_FORCE_ACCEPT ───────────────


def test_system_reassign_only_from_in_progress_and_only_ai_manager():
    snap_new = _snap(REQUEST_STATUS_NEW)
    assert Action.SYSTEM_REASSIGN not in allowed_actions(snap_new, AI_MANAGER)
    snap_work = _snap(REQUEST_STATUS_IN_PROGRESS, executor=EXECUTOR_ID)
    assert Action.SYSTEM_REASSIGN in allowed_actions(snap_work, AI_MANAGER)
    for actor in (DISPATCHER, AUTO_MANAGER, UNKNOWN_SYSTEM, MANAGER):
        assert Action.SYSTEM_REASSIGN not in allowed_actions(snap_work, actor), actor


def test_system_reassign_plans_like_manager_assign():
    result = _plan(
        _snap(REQUEST_STATUS_IN_PROGRESS, executor=EXECUTOR_ID),
        Action.SYSTEM_REASSIGN, AI_MANAGER, payload={"executor_id": 77},
        principal=PrincipalRef(kind="system", user_id=None, source="ai_manager",
                               system_actor="ai_manager"),
    )
    fields = _patch_fields(result)
    assert fields["status"] == (Op.SET, REQUEST_STATUS_IN_PROGRESS)
    assert fields["executor_id"] == (Op.SET, 77)
    assert fields["assignment_type"] == (Op.SET, "individual")
    assert fields["assigned_at"][0] is Op.SET_NOW
    assert "assigned_by" not in fields  # системный актор — SET_ACTOR писал бы NULL
    assert [d.kind for d in result.domain_ops] == ["create_assignment"]
    notify = [e for e in result.events if e.kind == "notify"]
    assert notify and notify[0].data["action"] == "system_reassign"


def test_system_reassign_same_executor_is_rejected():
    with pytest.raises(SameExecutor):
        _plan(_snap(REQUEST_STATUS_IN_PROGRESS, executor=EXECUTOR_ID),
              Action.SYSTEM_REASSIGN, AI_MANAGER, payload={"executor_id": EXECUTOR_ID},
              principal=PrincipalRef(kind="system", user_id=None, source="ai_manager",
                                     system_actor="ai_manager"))


def test_system_reassign_requires_executor_id():
    with pytest.raises(PayloadInvalid):
        _plan(_snap(REQUEST_STATUS_IN_PROGRESS, executor=EXECUTOR_ID),
              Action.SYSTEM_REASSIGN, AI_MANAGER, payload={"group": "plumber"},
              principal=PrincipalRef(kind="system", user_id=None, source="ai_manager",
                                     system_actor="ai_manager"))


def test_system_reassign_unreachable_by_status_resolution():
    """Legacy-вход «статус → действие» не должен резолвиться в системное
    переназначение (как EXECUTOR_CLAIM / SYSTEM_AUTO_PROMOTE)."""
    snap = _snap(REQUEST_STATUS_IN_PROGRESS, executor=EXECUTOR_ID)
    with pytest.raises(InvalidTransition):
        resolve_command(snap, AI_MANAGER, LegacyStatusIntent("c", REQUEST_STATUS_IN_PROGRESS))


def test_ai_manager_can_force_accept_only_from_completed():
    assert Action.MANAGER_FORCE_ACCEPT in allowed_actions(
        _snap(REQUEST_STATUS_COMPLETED, confirmed=True, executor=EXECUTOR_ID), AI_MANAGER)
    assert Action.MANAGER_FORCE_ACCEPT not in allowed_actions(
        _snap(REQUEST_STATUS_IN_PROGRESS, executor=EXECUTOR_ID), AI_MANAGER)
    # другие системные акторы не получают
    for actor in (DISPATCHER, AUTO_MANAGER):
        assert Action.MANAGER_FORCE_ACCEPT not in allowed_actions(
            _snap(REQUEST_STATUS_COMPLETED, confirmed=True, executor=EXECUTOR_ID), actor)



# ─────────────── ИИ-менеджер: SYSTEM_CLARIFY_RESUME ───────────────
def test_system_clarify_resume_only_from_clarification_and_only_ai_manager():
    from uk_management_bot.utils.constants import REQUEST_STATUS_CLARIFICATION as CLAR

    snap = _snap(CLAR)
    assert Action.SYSTEM_CLARIFY_RESUME in allowed_actions(snap, AI_MANAGER)
    for actor in (DISPATCHER, AUTO_MANAGER, UNKNOWN_SYSTEM, MANAGER):
        assert Action.SYSTEM_CLARIFY_RESUME not in allowed_actions(snap, actor), actor
    assert Action.SYSTEM_CLARIFY_RESUME not in allowed_actions(_snap(REQUEST_STATUS_NEW), AI_MANAGER)
    result = _plan(snap, Action.SYSTEM_CLARIFY_RESUME, AI_MANAGER, payload={},
                   principal=PrincipalRef(kind="system", user_id=None, source="ai_manager",
                                          system_actor="ai_manager"))
    assert _patch_fields(result)["status"] == (Op.SET, REQUEST_STATUS_NEW)


# ===========================================================================
# ADMIN_RESTORE: суперадмин возвращает отменённую заявку в работу (2026-11-23)
# ===========================================================================

SUPERADMIN = ActorContext(
    kind="user", user_id=MANAGER_ID, system_actor=None,
    roles=frozenset({"manager"}), active_role="manager", is_superadmin=True)


def test_admin_restore_plans_like_manager_assign():
    result = _plan(_snap(REQUEST_STATUS_CANCELLED, executor=EXECUTOR_ID),
                   Action.ADMIN_RESTORE, SUPERADMIN, payload={"executor_id": 77})
    fields = _patch_fields(result)
    assert fields["status"] == (Op.SET, REQUEST_STATUS_IN_PROGRESS)
    assert fields["executor_id"] == (Op.SET, 77)
    assert fields["assignment_type"] == (Op.SET, "individual")
    assert [d.kind for d in result.domain_ops] == ["create_assignment"]
    notify = [e for e in result.events if e.kind == "notify"]
    assert notify and notify[0].data["action"] == "admin_restore"


def test_admin_restore_to_previous_executor_is_allowed():
    """Вернуть тому же исполнителю — обычный случай, не «повтор назначения»."""
    result = _plan(_snap(REQUEST_STATUS_CANCELLED, executor=EXECUTOR_ID),
                   Action.ADMIN_RESTORE, SUPERADMIN, payload={"executor_id": EXECUTOR_ID})
    assert _patch_fields(result)["executor_id"] == (Op.SET, EXECUTOR_ID)


def test_admin_restore_requires_executor():
    with pytest.raises(PayloadInvalid):
        _plan(_snap(REQUEST_STATUS_CANCELLED), Action.ADMIN_RESTORE, SUPERADMIN, payload={})


def test_admin_restore_is_superadmin_only():
    snap = _snap(REQUEST_STATUS_CANCELLED, executor=EXECUTOR_ID)
    assert Action.ADMIN_RESTORE in allowed_actions(snap, SUPERADMIN)
    assert Action.ADMIN_RESTORE not in allowed_actions(snap, MANAGER)
    with pytest.raises(NotAuthorized):
        _plan(snap, Action.ADMIN_RESTORE, MANAGER, payload={"executor_id": EXECUTOR_ID})


@pytest.mark.parametrize("status", [REQUEST_STATUS_NEW, REQUEST_STATUS_IN_PROGRESS, REQUEST_STATUS_APPROVED])
def test_admin_restore_only_from_cancelled(status):
    assert Action.ADMIN_RESTORE not in allowed_actions(_snap(status, executor=EXECUTOR_ID), SUPERADMIN)


def test_status_intent_from_cancelled_resolves_to_admin_restore():
    """Дашборд шлёт PATCH {status: «В работе», executor_id} — движок сам выбирает действие."""
    snap = _snap(REQUEST_STATUS_CANCELLED, executor=EXECUTOR_ID)
    intent = LegacyStatusIntent("cmd-1", REQUEST_STATUS_IN_PROGRESS, {"executor_id": 77})
    assert resolve_command(snap, SUPERADMIN, intent).action is Action.ADMIN_RESTORE
    with pytest.raises(InvalidTransition):
        resolve_command(snap, MANAGER, intent)
