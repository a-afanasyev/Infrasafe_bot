"""Unit tests for AuthService."""
import json
import pytest
from unittest.mock import MagicMock, patch

from uk_management_bot.services.auth_service import AuthService


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_user(
    user_id=1,
    telegram_id=100,
    status="pending",
    role="applicant",
    roles='["applicant"]',
    active_role="applicant",
    language="ru",
    phone="+998901234567",
    verification_status="verified",
):
    user = MagicMock()
    user.phone = phone
    user.verification_status = verification_status
    user.id = user_id
    user.telegram_id = telegram_id
    user.status = status
    user.role = role
    user.roles = roles
    user.active_role = active_role
    user.language = language
    user.created_at = None
    user.username = "testuser"
    user.first_name = "Test"
    user.last_name = "User"
    user.specialization = None
    return user


def _make_db(user=None):
    """Build a minimal Session mock with chained query pattern."""
    db = MagicMock()
    q = MagicMock()
    q.filter.return_value.first.return_value = user
    q.filter.return_value.populate_existing.return_value.with_for_update.return_value.first.return_value = user
    q.filter.return_value.all.return_value = [user] if user else []
    q.all.return_value = [user] if user else []
    db.query.return_value = q
    return db


# ---------------------------------------------------------------------------
# __init__
# ---------------------------------------------------------------------------

class TestInit:
    def test_stores_db_reference(self):
        db = MagicMock()
        service = AuthService(db)
        assert service.db is db


# ---------------------------------------------------------------------------
# get_or_create_user  (async)
# ---------------------------------------------------------------------------

class TestGetOrCreateUser:
    @pytest.mark.asyncio
    async def test_returns_existing_user(self):
        user = _make_user()
        db = _make_db(user=user)

        service = AuthService(db)
        result = await service.get_or_create_user(100, "user", "First", "Last")

        assert result is user
        db.add.assert_not_called()

    @pytest.mark.asyncio
    async def test_creates_new_user_when_not_found(self):
        db = _make_db(user=None)

        service = AuthService(db)
        await service.get_or_create_user(200, "newuser", "New", "User")

        db.add.assert_called_once()
        db.commit.assert_called()

    @pytest.mark.asyncio
    async def test_new_user_has_correct_defaults(self):
        db = MagicMock()
        q = MagicMock()
        q.filter.return_value.first.return_value = None
        q.filter.return_value.populate_existing.return_value.with_for_update.return_value.first.return_value = None
        db.query.return_value = q

        created = []
        db.add.side_effect = lambda obj: created.append(obj)

        service = AuthService(db)
        await service.get_or_create_user(300, "u", "F", "L")

        assert len(created) == 1
        obj = created[0]
        assert obj.telegram_id == 300
        # PR-31/DB-060: legacy .role dropped — new users get roles JSON + active_role.
        assert obj.active_role == "applicant"
        assert obj.roles == '["applicant"]'
        assert obj.status == "pending"


# ---------------------------------------------------------------------------
# approve_user  (sync)
# ---------------------------------------------------------------------------

class TestApproveUser:
    def _db_for_approve(self, target_user, approver_user=None):
        """DB mock where first query returns target_user, second returns approver_user."""
        db = MagicMock()
        calls = [0]

        def query_side_effect(model):
            q = MagicMock()
            calls[0] += 1
            if calls[0] == 1:
                # user by id lookup
                q.filter.return_value.first.return_value = target_user
                q.filter.return_value.populate_existing.return_value.with_for_update.return_value.first.return_value = target_user
            elif calls[0] == 2:
                # approver lookup
                q.filter.return_value.first.return_value = approver_user or MagicMock()
                q.filter.return_value.populate_existing.return_value.with_for_update.return_value.first.return_value = approver_user or MagicMock()
            else:
                # additional lookups (target_user again for audit)
                q.filter.return_value.first.return_value = target_user
                q.filter.return_value.populate_existing.return_value.with_for_update.return_value.first.return_value = target_user
            return q

        db.query.side_effect = query_side_effect
        db.execute.return_value.scalar.return_value = "2026-01-01"
        return db

    def test_approves_pending_user(self):
        user = _make_user(status="pending")
        db = self._db_for_approve(user)

        service = AuthService(db)
        result = service.approve_user(1, approved_by=2)

        assert result == "ok"
        assert user.status == "approved"
        db.commit.assert_called()

    @pytest.mark.parametrize("phone,verification,code", [
        (None, "verified", "phone_required"),
        ("+998901234567", "pending", "verification_required"),
    ])
    def test_refuses_incomplete_resident(self, phone, verification, code):
        """Правило доступа: отказ — код (не False/«error»), статус не меняется."""
        user = _make_user(status="pending", phone=phone, verification_status=verification)
        db = self._db_for_approve(user)

        result = AuthService(db).approve_user(1, approved_by=2)

        assert result == code
        assert user.status == "pending"
        db.commit.assert_not_called()

    def test_staff_is_not_subject_to_resident_rule(self):
        user = _make_user(status="pending", roles='["executor"]', phone=None,
                          verification_status="pending")
        db = self._db_for_approve(user)

        assert AuthService(db).approve_user(1, approved_by=2) == "ok"

    def test_returns_true_if_already_approved(self):
        user = _make_user(status="approved")
        db = _make_db(user=user)

        service = AuthService(db)
        result = service.approve_user(1, approved_by=2)

        assert result == "ok"

    def test_returns_error_when_user_not_found(self):
        db = _make_db(user=None)

        service = AuthService(db)
        result = service.approve_user(999, approved_by=2)

        assert result == "error"

    def test_returns_error_on_db_exception(self):
        db = MagicMock()
        db.query.side_effect = Exception("DB error")

        service = AuthService(db)
        result = service.approve_user(1, approved_by=2)

        assert result == "error"
        db.rollback.assert_called()


# ---------------------------------------------------------------------------
# block_user  (sync)
# ---------------------------------------------------------------------------

class TestBlockUser:
    def _db_for_block(self, target_user):
        db = MagicMock()
        calls = [0]

        def query_side_effect(model):
            q = MagicMock()
            calls[0] += 1
            q.filter.return_value.first.return_value = target_user
            q.filter.return_value.populate_existing.return_value.with_for_update.return_value.first.return_value = target_user
            return q

        db.query.side_effect = query_side_effect
        db.execute.return_value.scalar.return_value = "2026-01-01"
        return db

    def test_blocks_approved_user(self):
        user = _make_user(status="approved")
        db = self._db_for_block(user)

        service = AuthService(db)
        result = service.block_user(1, blocked_by=2, reason="violation")

        assert result is True
        assert user.status == "blocked"

    def test_returns_true_if_already_blocked(self):
        user = _make_user(status="blocked")
        db = _make_db(user=user)

        service = AuthService(db)
        result = service.block_user(1, blocked_by=2)

        assert result is True

    def test_returns_false_when_user_not_found(self):
        db = _make_db(user=None)

        service = AuthService(db)
        result = service.block_user(999, blocked_by=2)

        assert result is False

    def test_rolls_back_on_exception(self):
        db = MagicMock()
        db.query.side_effect = Exception("DB error")

        service = AuthService(db)
        result = service.block_user(1, blocked_by=2)

        assert result is False
        db.rollback.assert_called()


# ---------------------------------------------------------------------------
# unblock_user  (sync)
# ---------------------------------------------------------------------------

class TestUnblockUser:
    def _db_for_unblock(self, target_user):
        db = MagicMock()

        def query_side_effect(model):
            q = MagicMock()
            q.filter.return_value.first.return_value = target_user
            q.filter.return_value.populate_existing.return_value.with_for_update.return_value.first.return_value = target_user
            return q

        db.query.side_effect = query_side_effect
        db.execute.return_value.scalar.return_value = "2026-01-01"
        return db

    def test_unblocks_blocked_user(self):
        user = _make_user(status="blocked")
        db = self._db_for_unblock(user)

        service = AuthService(db)
        result = service.unblock_user(1, unblocked_by=2)

        assert result == "approved"
        assert user.status == "approved"

    def test_incomplete_resident_returns_to_pending(self):
        """Без телефона житель после разблокировки — в онбординг, не в доступ;
        аудит пишет фактический статус."""
        user = _make_user(status="blocked", phone=None)
        db = self._db_for_unblock(user)

        result = AuthService(db).unblock_user(1, unblocked_by=2)

        assert result == "pending"
        assert user.status == "pending"
        audit = db.add.call_args.args[0]
        assert json.loads(audit.details)["new_status"] == "pending"

    def test_returns_error_when_not_blocked(self):
        user = _make_user(status="approved")
        db = _make_db(user=user)

        service = AuthService(db)
        result = service.unblock_user(1, unblocked_by=2)

        assert result == "error"

    def test_returns_error_when_user_not_found(self):
        db = _make_db(user=None)

        service = AuthService(db)
        result = service.unblock_user(999, unblocked_by=2)

        assert result == "error"


# ---------------------------------------------------------------------------
# assign_role  (sync)
# ---------------------------------------------------------------------------

class TestAssignRole:
    def _db_with_user_roles(self, user, roles_json):
        user.roles = roles_json
        db = MagicMock()

        def query_side_effect(model):
            q = MagicMock()
            q.filter.return_value.first.return_value = user
            q.filter.return_value.populate_existing.return_value.with_for_update.return_value.first.return_value = user
            return q

        db.query.side_effect = query_side_effect
        db.execute.return_value.scalar.return_value = "2026-01-01"
        return db

    def test_adds_new_role(self):
        user = _make_user(roles='["applicant"]', active_role="applicant")
        db = self._db_with_user_roles(user, '["applicant"]')

        service = AuthService(db)
        result = service.assign_role(1, "executor", assigned_by=2)

        assert result is True
        roles = json.loads(user.roles)
        assert "executor" in roles

    def test_returns_true_if_role_already_exists(self):
        user = _make_user(roles='["applicant", "executor"]', active_role="executor")
        db = self._db_with_user_roles(user, '["applicant", "executor"]')

        service = AuthService(db)
        result = service.assign_role(1, "executor", assigned_by=2)

        assert result is True

    def test_returns_false_for_invalid_role(self):
        user = _make_user()
        db = self._db_with_user_roles(user, '["applicant"]')

        service = AuthService(db)
        result = service.assign_role(1, "superadmin", assigned_by=2)

        assert result is False

    def test_returns_false_when_user_not_found(self):
        db = _make_db(user=None)

        service = AuthService(db)
        result = service.assign_role(999, "executor", assigned_by=2)

        assert result is False


# ---------------------------------------------------------------------------
# remove_role  (sync)
# ---------------------------------------------------------------------------

class TestRemoveRole:
    def _db_with_user_roles(self, user):
        db = MagicMock()

        def query_side_effect(model):
            q = MagicMock()
            q.filter.return_value.first.return_value = user
            q.filter.return_value.populate_existing.return_value.with_for_update.return_value.first.return_value = user
            return q

        db.query.side_effect = query_side_effect
        db.execute.return_value.scalar.return_value = "2026-01-01"
        return db

    def test_removes_role_from_multi_role_user(self):
        user = _make_user(roles='["applicant", "executor"]', active_role="applicant")
        db = self._db_with_user_roles(user)

        service = AuthService(db)
        result = service.remove_role(1, "executor", removed_by=2)

        assert result is True
        roles = json.loads(user.roles)
        assert "executor" not in roles

    def test_returns_false_when_removing_last_role(self):
        user = _make_user(roles='["applicant"]', active_role="applicant")
        db = self._db_with_user_roles(user)

        service = AuthService(db)
        result = service.remove_role(1, "applicant", removed_by=2)

        assert result is False

    def test_returns_true_when_role_not_present(self):
        user = _make_user(roles='["applicant"]', active_role="applicant")
        db = self._db_with_user_roles(user)

        service = AuthService(db)
        result = service.remove_role(1, "executor", removed_by=2)

        assert result is True

    def test_refuses_executor_removal_from_engineer(self):
        user = _make_user(roles='["executor", "engineer", "applicant"]', active_role="executor")
        service = AuthService(self._db_with_user_roles(user))

        assert service.remove_role(1, "executor", removed_by=2) is False
        assert json.loads(user.roles) == ["executor", "engineer", "applicant"]

    def test_refuses_engineer_removal_from_bot(self):
        """Инженера выдаёт и снимает только веб-админка ролей (rbac.manage)."""
        user = _make_user(roles='["executor", "engineer"]', active_role="executor")
        service = AuthService(self._db_with_user_roles(user))

        assert service.remove_role(1, "engineer", removed_by=2) is False
        assert "engineer" in json.loads(user.roles)

    def test_refuses_roles_without_bot_buttons(self):
        """callback_data шлёт клиент: свою роль из веб-админки бот не снимает."""
        user = _make_user(roles='["executor", "senior_exec"]', active_role="executor")
        service = AuthService(self._db_with_user_roles(user))

        assert service.remove_role(1, "senior_exec", removed_by=2) is False
        assert "senior_exec" in json.loads(user.roles)

    def test_engineer_never_becomes_active_role(self):
        user = _make_user(roles='["manager", "engineer", "executor"]', active_role="manager")
        user.id = 1
        service = AuthService(self._db_with_user_roles(user))
        with patch.object(service, "_refuse_privileged", return_value=False):
            assert service.remove_role(1, "manager", removed_by=2) is True

        assert user.active_role == "executor"

    def test_switches_active_role_when_active_removed(self):
        # A10-INT-01: цель с ролью manager теперь защищена от модерации —
        # сценарий переключения active_role проверяем на рядовом сотруднике.
        user = _make_user(roles='["executor", "inspector"]', active_role="executor")
        db = self._db_with_user_roles(user)

        service = AuthService(db)
        service.remove_role(1, "executor", removed_by=2)

        assert user.active_role != "executor"


# ---------------------------------------------------------------------------
# get_user_roles  (sync)
# ---------------------------------------------------------------------------

class TestGetUserRoles:
    def test_returns_roles_list(self):
        user = _make_user(roles='["applicant", "executor"]')
        db = _make_db(user=user)

        service = AuthService(db)
        roles = service.get_user_roles(1)

        assert roles == ["applicant", "executor"]

    def test_returns_empty_when_user_not_found(self):
        db = _make_db(user=None)

        service = AuthService(db)
        roles = service.get_user_roles(999)

        assert roles == []

    def test_non_json_string_parsed_as_csv(self):
        # COD-01: get_user_roles delegates to the canonical parse_roles_safe,
        # which treats a non-JSON string as CSV. A single garbage token yields a
        # single-element list (harmless — it matches no real role downstream).
        # Previously the inline json.loads raised and returned [].
        user = _make_user(roles="not-json")
        db = _make_db(user=user)

        service = AuthService(db)
        roles = service.get_user_roles(1)

        assert roles == ["not-json"]

    def test_csv_roles_parsed(self):
        # COD-01: legacy CSV roles column now parses correctly (was [] before).
        user = _make_user(roles="executor,manager")
        db = _make_db(user=user)

        service = AuthService(db)
        assert service.get_user_roles(1) == ["executor", "manager"]

    def test_returns_empty_when_roles_is_none(self):
        user = _make_user(roles=None)
        db = _make_db(user=user)

        service = AuthService(db)
        roles = service.get_user_roles(1)

        assert roles == []


# ---------------------------------------------------------------------------
# set_active_role  (async)
# ---------------------------------------------------------------------------

class TestSetActiveRole:
    @pytest.mark.asyncio
    async def test_sets_role_when_in_list(self):
        user = _make_user(roles='["applicant", "executor"]')
        db = _make_db(user=user)

        service = AuthService(db)
        result = await service.set_active_role(100, "executor")

        assert result is True
        assert user.active_role == "executor"

    @pytest.mark.asyncio
    async def test_returns_false_when_role_not_in_list(self):
        user = _make_user(roles='["applicant"]')
        db = _make_db(user=user)

        service = AuthService(db)
        result = await service.set_active_role(100, "manager")

        assert result is False

    @pytest.mark.asyncio
    async def test_returns_false_when_user_not_found(self):
        db = _make_db(user=None)

        service = AuthService(db)
        result = await service.set_active_role(999, "executor")

        assert result is False


# ---------------------------------------------------------------------------
# Trust invariant: manager/admin ⇒ verification_status = "verified"
# ---------------------------------------------------------------------------

class TestTrustVerificationInvariant:
    """Менеджер/админ — корень доверия: при выдаче роли сразу verified,
    чтобы они не зависали в очереди одобрения (кнопка защищена guard'ом)."""

    def _db_with_user(self, user):
        db = MagicMock()

        def query_side_effect(model):
            q = MagicMock()
            q.filter.return_value.first.return_value = user
            q.filter.return_value.populate_existing.return_value.with_for_update.return_value.first.return_value = user
            return q

        db.query.side_effect = query_side_effect
        db.execute.return_value.scalar.return_value = "2026-01-01"
        return db

    def test_assign_manager_role_marks_verified(self):
        user = _make_user(roles='["applicant"]', active_role="applicant")
        user.verification_status = "pending"
        db = self._db_with_user(user)

        service = AuthService(db)
        result = service.assign_role(1, "manager", assigned_by=2)

        assert result is True
        assert user.verification_status == "verified"

    def test_assign_executor_role_does_not_verify(self):
        user = _make_user(roles='["applicant"]', active_role="applicant")
        user.verification_status = "pending"
        db = self._db_with_user(user)

        service = AuthService(db)
        result = service.assign_role(1, "executor", assigned_by=2)

        assert result is True
        assert user.verification_status == "pending"

    @pytest.mark.asyncio
    async def test_invite_join_as_manager_marks_verified(self):
        user = _make_user(roles=None, active_role=None)
        user.verification_status = "pending"
        service = AuthService(MagicMock())
        # AUD3-07: process_invite_join делегирует sync-ядру, оно и резолвит
        # get_or_create_user_sync — патч бьём именно туда.
        service.get_or_create_user_sync = MagicMock(return_value=user)

        result = await service.process_invite_join(100, {"role": "manager"})

        assert result is user
        assert user.verification_status == "verified"

    @pytest.mark.asyncio
    async def test_invite_join_as_executor_stays_pending(self):
        user = _make_user(roles=None, active_role=None)
        user.verification_status = "pending"
        service = AuthService(MagicMock())
        service.get_or_create_user_sync = MagicMock(return_value=user)

        result = await service.process_invite_join(100, {"role": "executor"})

        assert result is user
        assert user.verification_status == "pending"

    def test_make_admin_by_password_marks_verified(self):
        user = _make_user(roles='["applicant"]', active_role="applicant")
        user.verification_status = "pending"
        db = self._db_with_user(user)
        service = AuthService(db)

        with patch("uk_management_bot.config.settings.settings") as mock_settings:
            mock_settings.ADMIN_PASSWORD = "secret"
            result = service.make_admin_by_password_sync(100, "secret")

        assert result is True
        assert user.verification_status == "verified"

    def test_make_admin_by_password_grants_only_manager(self):
        """SEC-06 (least privilege): /admin выдаёт только ["manager"],
        а не весь набор ролей скопом."""
        user = _make_user(roles='["applicant"]', active_role="applicant")
        user.verification_status = "pending"
        db = self._db_with_user(user)
        service = AuthService(db)

        with patch("uk_management_bot.config.settings.settings") as mock_settings:
            mock_settings.ADMIN_PASSWORD = "secret"
            result = service.make_admin_by_password_sync(100, "secret")

        assert result is True
        assert user.roles == '["manager"]'
        assert user.active_role == "manager"
