"""Unit tests for admin_service — the only backend surface for Admin user
management and system stats (Requirements §2.3 / task Part 2.3). The
last-active-admin guard is the one safety-critical rule here: the system
must never be left with zero active admins."""

import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from app.models.enums import AccountStatus, SupportRequestStatus, UserRole
from app.models.support import SupportRequest
from app.models.user import User
from app.schemas.admin import AdminUserCreate, AdminUserUpdate
from app.services import admin_service


def _make_user(**overrides) -> User:
    defaults = dict(
        id=uuid.uuid4(),
        email="user@example.com",
        hashed_password="x",
        full_name="User One",
        role=UserRole.STUDENT,
        is_active=True,
        account_status=AccountStatus.ACTIVE,
        created_at=datetime.now(UTC),
    )
    defaults.update(overrides)
    return User(**defaults)


def _mock_db(*, scalar_results=None, execute_scalars: list | None = None, execute_rows: list | None = None):
    db = MagicMock()
    db.get = AsyncMock(return_value=None)
    db.commit = AsyncMock()
    db.refresh = AsyncMock()
    if scalar_results is not None:
        db.scalar = AsyncMock(side_effect=scalar_results)
    else:
        db.scalar = AsyncMock(return_value=0)

    execute_result = MagicMock()
    execute_result.scalars.return_value.all.return_value = execute_scalars or []
    execute_result.all.return_value = execute_rows or []
    execute_result.first.return_value = execute_rows[0] if execute_rows else None
    db.execute = AsyncMock(return_value=execute_result)
    return db


# --- create_user (the only way to create Teacher/Admin accounts) ----------------------


async def test_create_user_creates_teacher_account() -> None:
    db = _mock_db(scalar_results=[None, False, False])  # no existing user; retired-email table present; address not retired

    user = await admin_service.create_user(
        db,
        payload=AdminUserCreate(
            email="new.teacher@example.com",
            password="secret123",
            fullName="New Teacher",
            role=UserRole.TEACHER,
        ),
    )

    assert user.email == "new.teacher@example.com"
    assert user.role == UserRole.TEACHER
    assert user.hashed_password != "secret123"
    db.add.assert_called_once()
    db.commit.assert_awaited_once()


async def test_create_user_rejects_duplicate_email() -> None:
    existing = _make_user(email="dup@example.com")
    db = _mock_db(scalar_results=[existing])

    with pytest.raises(HTTPException) as exc_info:
        await admin_service.create_user(
            db,
            payload=AdminUserCreate(
                email="dup@example.com", password="secret123", fullName="X", role=UserRole.ADMIN
            ),
        )

    assert exc_info.value.status_code == 409


# --- list_users ----------------------------------------------------------------------


async def test_list_users_returns_paginated_results() -> None:
    users = [_make_user(full_name=f"User {i}") for i in range(3)]
    db = _mock_db(scalar_results=[3], execute_scalars=users)

    result = await admin_service.list_users(
        db, search=None, role=None, is_active=None, account_status=None, page=1, page_size=20
    )

    assert len(result.items) == 3
    assert result.page_info.total_items == 3
    assert result.page_info.total_pages == 1


# --- update_user / last-active-admin guard --------------------------------------------


async def test_update_user_changes_role_and_name() -> None:
    user = _make_user(role=UserRole.STUDENT)
    db = _mock_db(scalar_results=[1])  # other active admins (irrelevant: not demoting an admin)
    db.get = AsyncMock(return_value=user)

    result = await admin_service.update_user(
        db, user_id=user.id, payload=AdminUserUpdate(fullName="New Name", role=UserRole.TEACHER)
    )

    assert result.full_name == "New Name"
    assert result.role == UserRole.TEACHER
    db.commit.assert_awaited_once()


async def test_update_user_rejects_deactivating_last_active_admin() -> None:
    admin = _make_user(role=UserRole.ADMIN, is_active=True)
    db = _mock_db(scalar_results=[0])  # zero OTHER active admins
    db.get = AsyncMock(return_value=admin)

    with pytest.raises(HTTPException) as exc_info:
        await admin_service.update_user(db, user_id=admin.id, payload=AdminUserUpdate(isActive=False))

    assert exc_info.value.status_code == 400
    db.commit.assert_not_awaited()


async def test_update_user_rejects_demoting_last_active_admin() -> None:
    admin = _make_user(role=UserRole.ADMIN, is_active=True)
    db = _mock_db(scalar_results=[0])
    db.get = AsyncMock(return_value=admin)

    with pytest.raises(HTTPException) as exc_info:
        await admin_service.update_user(
            db, user_id=admin.id, payload=AdminUserUpdate(role=UserRole.TEACHER)
        )

    assert exc_info.value.status_code == 400


async def test_update_user_allows_demoting_admin_when_another_active_admin_exists() -> None:
    admin = _make_user(role=UserRole.ADMIN, is_active=True)
    db = _mock_db(scalar_results=[1])  # one other active admin exists
    db.get = AsyncMock(return_value=admin)

    result = await admin_service.update_user(
        db, user_id=admin.id, payload=AdminUserUpdate(role=UserRole.TEACHER)
    )

    assert result.role == UserRole.TEACHER


async def test_update_user_allows_deactivating_non_admin() -> None:
    student = _make_user(role=UserRole.STUDENT, is_active=True)
    db = _mock_db(scalar_results=[])
    db.get = AsyncMock(return_value=student)

    result = await admin_service.update_user(db, user_id=student.id, payload=AdminUserUpdate(isActive=False))

    assert result.is_active is False



# --- Primary Admin guard (owner policy 2026-12-07) --------------------------------------


@pytest.mark.parametrize(
    "payload",
    [
        AdminUserUpdate(isActive=False),
        AdminUserUpdate(role=UserRole.TEACHER),
        AdminUserUpdate(role=UserRole.STUDENT),
        AdminUserUpdate(accountStatus=AccountStatus.PENDING_ACTIVATION),
    ],
)
@pytest.mark.parametrize("email", ["admin@tlearn.edu.vn", " Admin@TLearn.edu.vn "])
async def test_update_user_refuses_any_state_change_of_the_primary_admin(payload, email) -> None:
    primary = _make_user(email=email, role=UserRole.ADMIN, is_active=True)
    db = _mock_db(scalar_results=[5])  # many other active admins: the Primary Admin rule does not depend on them
    db.get = AsyncMock(return_value=primary)

    with pytest.raises(HTTPException) as exc_info:
        await admin_service.update_user(db, user_id=primary.id, payload=payload)

    assert exc_info.value.status_code == 400
    assert "Primary Admin" in str(exc_info.value.detail)
    assert primary.role == UserRole.ADMIN and primary.is_active is True and primary.account_status == AccountStatus.ACTIVE
    db.commit.assert_not_awaited()


async def test_update_user_allows_the_primary_admin_name_and_no_op_values() -> None:
    primary = _make_user(email="admin@tlearn.edu.vn", role=UserRole.ADMIN, is_active=True)
    db = _mock_db(scalar_results=[0])
    db.get = AsyncMock(return_value=primary)

    result = await admin_service.update_user(
        db, user_id=primary.id, payload=AdminUserUpdate(fullName="Quản trị", role=UserRole.ADMIN, isActive=True)
    )

    assert result.full_name == "Quản trị" and result.role == UserRole.ADMIN and result.is_active is True


async def test_update_user_still_allows_locking_another_admin() -> None:
    other = _make_user(email="other.admin@example.com", role=UserRole.ADMIN, is_active=True)
    db = _mock_db(scalar_results=[1])
    db.get = AsyncMock(return_value=other)

    result = await admin_service.update_user(db, user_id=other.id, payload=AdminUserUpdate(isActive=False))

    assert result.is_active is False


# --- account activation (ACCOUNT_ACTIVATION_IMPLEMENTATION_REPORT.md) ----------------


async def test_update_user_activates_pending_student() -> None:
    pending_student = _make_user(
        role=UserRole.STUDENT, account_status=AccountStatus.PENDING_ACTIVATION
    )
    db = _mock_db(scalar_results=[])  # not touching an admin, guard query irrelevant
    db.get = AsyncMock(return_value=pending_student)

    result = await admin_service.update_user(
        db, user_id=pending_student.id, payload=AdminUserUpdate(accountStatus=AccountStatus.ACTIVE)
    )

    assert result.account_status == AccountStatus.ACTIVE
    # Activation touches only account_status -- role/email/full_name/is_active
    # and any relationship-backed data (e.g. speaking history) are untouched
    # by this function, which never mutates anything beyond the 4 fields it
    # explicitly checks `payload` for.
    assert result.role == UserRole.STUDENT
    assert result.is_active is True
    db.commit.assert_awaited_once()


async def test_update_user_activates_pending_teacher() -> None:
    pending_teacher = _make_user(
        role=UserRole.TEACHER, account_status=AccountStatus.PENDING_ACTIVATION
    )
    db = _mock_db(scalar_results=[])
    db.get = AsyncMock(return_value=pending_teacher)

    result = await admin_service.update_user(
        db, user_id=pending_teacher.id, payload=AdminUserUpdate(accountStatus=AccountStatus.ACTIVE)
    )

    assert result.account_status == AccountStatus.ACTIVE
    assert result.role == UserRole.TEACHER


async def test_update_user_can_re_restrict_an_activated_account() -> None:
    """Task §3.6 -- re-restricting an already-activated account is simply
    flipping account_status back to PENDING_ACTIVATION, not a new state."""
    active_student = _make_user(role=UserRole.STUDENT, account_status=AccountStatus.ACTIVE)
    db = _mock_db(scalar_results=[])
    db.get = AsyncMock(return_value=active_student)

    result = await admin_service.update_user(
        db,
        user_id=active_student.id,
        payload=AdminUserUpdate(accountStatus=AccountStatus.PENDING_ACTIVATION),
    )

    assert result.account_status == AccountStatus.PENDING_ACTIVATION


async def test_update_user_without_account_status_in_payload_leaves_it_unchanged() -> None:
    pending_student = _make_user(
        role=UserRole.STUDENT, account_status=AccountStatus.PENDING_ACTIVATION
    )
    db = _mock_db(scalar_results=[])
    db.get = AsyncMock(return_value=pending_student)

    result = await admin_service.update_user(
        db, user_id=pending_student.id, payload=AdminUserUpdate(fullName="Renamed Only")
    )

    assert result.full_name == "Renamed Only"
    assert result.account_status == AccountStatus.PENDING_ACTIVATION


async def test_get_user_raises_404_for_unknown_id() -> None:
    db = _mock_db()
    db.get = AsyncMock(return_value=None)

    with pytest.raises(HTTPException) as exc_info:
        await admin_service.get_user(db, user_id=uuid.uuid4())

    assert exc_info.value.status_code == 404


# --- get_system_stats ------------------------------------------------------------------


async def test_get_system_stats_maps_each_count_field() -> None:
    # 15 counts, in the exact order get_system_stats issues them -- added
    # pending_activation_users (ACCOUNT_ACTIVATION_IMPLEMENTATION_REPORT.md),
    # issued right after active_users, shifting every count after it by one.
    values = list(range(1, 16))
    db = _mock_db(scalar_results=values)

    stats = await admin_service.get_system_stats(db)

    assert stats.total_users == 1
    assert stats.total_students == 2
    assert stats.total_teachers == 3
    assert stats.total_admins == 4
    assert stats.active_users == 5
    assert stats.pending_activation_users == 6
    assert stats.inactive_users == stats.total_users - stats.active_users
    assert stats.total_courses == 7
    assert stats.total_lessons == 8
    assert stats.total_enrollments == 9
    assert stats.total_assignments == 10
    assert stats.total_submissions == 11
    assert stats.total_graded_submissions == 12
    assert stats.total_speaking_submissions == 13
    assert stats.total_chat_sessions == 14
    assert stats.open_support_requests == 15


# --- support requests --------------------------------------------------------------------


async def test_resolve_support_request_marks_resolved() -> None:
    req = SupportRequest(
        id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        message="Slide bị lỗi hiển thị",
        status=SupportRequestStatus.OPEN,
        created_at=datetime.now(UTC),
    )
    reporter = _make_user(id=req.user_id, full_name="Reporter")
    db = _mock_db(execute_rows=[(req, reporter, None, None)])
    db.get = AsyncMock(return_value=req)

    result = await admin_service.resolve_support_request(db, request_id=req.id)

    assert req.status == SupportRequestStatus.RESOLVED
    assert result.status == SupportRequestStatus.RESOLVED
    assert result.user_full_name == "Reporter"
    db.commit.assert_awaited_once()


async def test_support_request_of_an_archived_identity_keeps_its_row_with_the_archive_label() -> None:
    """Identity separation (i7f2d4e6a8b0): the requester's login row is gone; the request is still listed, labelled, without e-mail."""
    from app.models.identity import ArchivedIdentity

    req = SupportRequest(id=uuid.uuid4(), user_id=uuid.uuid4(), message="m", status=SupportRequestStatus.OPEN, created_at=datetime.now(UTC))
    archived = ArchivedIdentity(principal_id=req.user_id, original_role="student", display_label="Tài khoản đã lưu trữ · Học viên · abcd1234",
                                archived_at=datetime.now(UTC), archived_via="operator", operation_id=uuid.uuid4())
    db = _mock_db(execute_rows=[(req, None, None, archived)])
    db.get = AsyncMock(return_value=req)

    result = await admin_service.resolve_support_request(db, request_id=req.id)

    assert result.user_full_name == "Tài khoản đã lưu trữ · Học viên · abcd1234"
    assert result.user_email is None and result.user_id == req.user_id


async def test_resolve_support_request_raises_404_for_unknown_id() -> None:
    db = _mock_db()
    db.get = AsyncMock(return_value=None)

    with pytest.raises(HTTPException) as exc_info:
        await admin_service.resolve_support_request(db, request_id=uuid.uuid4())

    assert exc_info.value.status_code == 404


def _rows(pairs: list) -> MagicMock:
    result = MagicMock()
    result.all.return_value = pairs
    return result


async def test_get_timeseries_fills_empty_days_and_accumulates_user_growth() -> None:
    today = datetime.now(UTC).date()
    yesterday = today - timedelta(days=1)
    db = MagicMock()
    # execute() order in get_timeseries: new users, completions, submissions,
    # chat questions, speaking sessions, then the 3 grouped breakdowns.
    db.execute = AsyncMock(
        side_effect=[
            _rows([(yesterday, 2), (today, 1)]),  # new users
            _rows([(today, 4)]),  # lesson completions
            _rows([]),  # submissions
            _rows([(yesterday, 3)]),  # chat questions
            _rows([]),  # speaking sessions
            _rows([(AccountStatus.ACTIVE, 7), (AccountStatus.PENDING_ACTIVATION, 1)]),
            _rows([(UserRole.STUDENT, 6), (UserRole.TEACHER, 2)]),
            _rows([]),
        ]
    )
    db.scalar = AsyncMock(return_value=10)  # users created before the window

    result = await admin_service.get_timeseries(db, days=7)

    assert result.days == 7
    assert len(result.user_growth) == 7 and len(result.activity) == 7
    assert result.user_growth[0].cumulative_users == 10  # baseline, no new users that day
    assert result.user_growth[-2].new_users == 2 and result.user_growth[-2].cumulative_users == 12
    assert result.user_growth[-1].new_users == 1 and result.user_growth[-1].cumulative_users == 13
    assert result.activity[-1].lesson_completions == 4
    assert result.activity[-2].chat_questions == 3
    assert sum(p.submissions for p in result.activity) == 0  # no fabricated values
    assert [(c.key, c.count) for c in result.account_statuses] == [
        ("active", 7),
        ("pending_activation", 1),
    ]
    assert [(c.key, c.count) for c in result.roles] == [("student", 6), ("teacher", 2)]
    assert result.course_levels == []
