"""Правило фото N2 («Материалы v2», этап 0) в чистом каноне.

«Выполнена» (EXECUTOR_COMPLETE / MANAGER_COMPLETE) требует фото «до» и
«после». Факты о фото лежат в снимке (`WorkflowSnapshot.photos`); None —
правило выключено, поведение прежнее.
"""
from datetime import datetime, timedelta, timezone

import pytest

from uk_management_bot.utils.constants import (
    REQUEST_STATUS_CANCELLED,
    REQUEST_STATUS_EXECUTED,
    REQUEST_STATUS_IN_PROGRESS,
)
from uk_management_bot.utils.request_workflow import (
    Action,
    ActionCommand,
    ActorContext,
    NotAuthorized,
    PhotoFacts,
    PayloadInvalid,
    PhotosRequired,
    PrincipalRef,
    RequestState,
    WorkflowSnapshot,
    plan_transition,
)

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
RULES_FROM = NOW - timedelta(days=1)
EXECUTOR_ID, MANAGER_ID = 4, 5


def _user(uid, role):
    return ActorContext(kind="user", user_id=uid, system_actor=None,
                        roles=frozenset({role}), active_role=role)


EXECUTOR = _user(EXECUTOR_ID, "executor")
MANAGER = _user(MANAGER_ID, "manager")


def _snap(photos, *, assigned_at=NOW):
    return WorkflowSnapshot(
        request=RequestState(
            request_number="261209-001", user_id=1,
            status=REQUEST_STATUS_IN_PROGRESS, executor_id=EXECUTOR_ID,
            assigned_at=assigned_at),
        active_assignment_executor_id=EXECUTOR_ID,
        photos=photos,
    )


def _plan(snap, action=Action.EXECUTOR_COMPLETE, actor=EXECUTOR, payload=None):
    return plan_transition(
        snap, ActionCommand("cmd-1", action, payload or {}), actor,
        PrincipalRef("user", actor.user_id, "telegram"), NOW)


@pytest.mark.parametrize("action,actor", [
    (Action.EXECUTOR_COMPLETE, EXECUTOR),
    (Action.MANAGER_COMPLETE, MANAGER),
])
@pytest.mark.parametrize("before,after,missing", [
    (0, 0, ("before", "after")),
    (1, 0, ("after",)),
    (0, 1, ("before",)),
    (1, 1, ()),
    (3, 2, ()),
])
def test_all_group_combinations(action, actor, before, after, missing):
    snap = _snap(PhotoFacts(before=before, after=after, rules_from=RULES_FROM))
    if not missing:
        assert _plan(snap, action, actor).new_canon_status == REQUEST_STATUS_EXECUTED
        return
    with pytest.raises(PhotosRequired) as exc:
        _plan(snap, action, actor)
    assert exc.value.missing == missing
    assert str(exc.value) == "photos_required:" + ",".join(missing)


def test_rule_off_keeps_previous_behaviour():
    """Флаг выключен → фактов в снимке нет → фото не требуются."""
    assert _plan(_snap(None)).new_canon_status == REQUEST_STATUS_EXECUTED


@pytest.mark.parametrize("assigned_at", [
    RULES_FROM - timedelta(minutes=1),                          # взята до включения (Р27)
    (RULES_FROM - timedelta(minutes=1)).replace(tzinfo=None),   # naive из sqlite
    None,                                                       # legacy: момент неизвестен
])
def test_transition_period_requires_only_after(assigned_at):
    ok = _snap(PhotoFacts(before=0, after=1, rules_from=RULES_FROM),
               assigned_at=assigned_at)
    assert _plan(ok).new_canon_status == REQUEST_STATUS_EXECUTED
    with pytest.raises(PhotosRequired) as exc:
        _plan(_snap(PhotoFacts(rules_from=RULES_FROM), assigned_at=assigned_at))
    assert exc.value.missing == ("after",)


def test_taken_exactly_at_rules_from_requires_before():
    with pytest.raises(PhotosRequired) as exc:
        _plan(_snap(PhotoFacts(after=1, rules_from=RULES_FROM),
                    assigned_at=RULES_FROM))
    assert exc.value.missing == ("before",)


def test_no_rules_from_requires_before_for_everyone():
    with pytest.raises(PhotosRequired) as exc:
        _plan(_snap(PhotoFacts(after=1), assigned_at=None))
    assert exc.value.missing == ("before",)


def test_stranger_gets_not_authorized_not_photo_facts():
    """Авторизация раньше правила: чужой по отказу не узнаёт, есть ли фото."""
    with pytest.raises(NotAuthorized):
        _plan(_snap(PhotoFacts(rules_from=RULES_FROM)), actor=_user(99, "executor"))


def test_other_actions_ignore_photo_facts():
    res = _plan(_snap(PhotoFacts(rules_from=RULES_FROM)), Action.CANCEL, MANAGER,
                {"reason": "дубль"})
    assert res.new_canon_status == REQUEST_STATUS_CANCELLED


# ── «Решено без выезда» (И4) ───────────────────────────────────────────

NO_PHOTOS = PhotoFacts(before=0, after=0, rules_from=RULES_FROM)


def test_no_visit_closes_without_photos_and_stores_reason():
    res = _plan(_snap(NO_PHOTOS), Action.MANAGER_COMPLETE, MANAGER,
                {"no_visit_reason": "  Решили по телефону  "})
    assert res.new_canon_status == REQUEST_STATUS_EXECUTED
    assert ("no_visit_reason", "set", "Решили по телефону") in [
        (f, op.value, v) for f, op, v in res.patch]


def test_no_visit_is_refused_to_executor():
    with pytest.raises(PayloadInvalid):
        _plan(_snap(NO_PHOTOS), Action.EXECUTOR_COMPLETE, EXECUTOR,
              {"no_visit_reason": "сам решил"})


@pytest.mark.parametrize("reason", ["", "   "])
def test_no_visit_requires_reason_text(reason):
    with pytest.raises(PayloadInvalid):
        _plan(_snap(NO_PHOTOS), Action.MANAGER_COMPLETE, MANAGER, {"no_visit_reason": reason})


def test_regular_completion_clears_no_visit_mark():
    """Возврат и повторное выполнение уже с выездом — пометка снимается."""
    res = _plan(_snap(PhotoFacts(before=1, after=1, rules_from=RULES_FROM)))
    assert ("no_visit_reason", "clear", None) in [(f, op.value, v) for f, op, v in res.patch]
