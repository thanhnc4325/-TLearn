"""LOCAL-RAG-15C-6A: unit tests for the auth dependency chain used by every
protected route (including the AI Tutor chat route) -- `get_current_user()`
and `require_role()`. Role and `is_active` checks live here, NOT in
`chat_service.send_chat_message()`, which always receives an already
role-filtered, already-active `User` object by the time it runs in
production. `decode_token()` is mocked at the `app.core.deps` import site so
no real JWT is ever created, decoded, or needed -- the `token` argument is
just a placeholder string that is never actually parsed."""

import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from app.core.deps import (
    get_current_active_user,
    get_current_user,
    get_current_user_unchecked,
    require_active_role,
    require_role,
)
from app.models.enums import AccountStatus, UserRole
from app.models.user import User


def _make_user(
    *, role: UserRole, is_active: bool, account_status: AccountStatus = AccountStatus.ACTIVE
) -> User:
    return User(
        id=uuid.uuid4(),
        email="u@example.com",
        hashed_password="x",
        full_name="U",
        role=role,
        is_active=is_active,
        account_status=account_status,
    )


async def test_get_current_user_rejects_inactive_user() -> None:
    user = _make_user(role=UserRole.STUDENT, is_active=False)
    db = MagicMock()
    db.get = AsyncMock(return_value=user)

    with patch(
        "app.core.deps.decode_token",
        return_value={"sub": str(user.id), "type": "access"},
    ):
        with pytest.raises(HTTPException) as exc_info:
            await get_current_user_unchecked(token="mocked-token-never-decoded-for-real", db=db)

    assert exc_info.value.status_code == 401


async def test_get_current_user_allows_active_user() -> None:
    user = _make_user(role=UserRole.STUDENT, is_active=True)
    db = MagicMock()
    db.get = AsyncMock(return_value=user)

    with patch(
        "app.core.deps.decode_token",
        return_value={"sub": str(user.id), "type": "access"},
    ):
        result = await get_current_user_unchecked(token="mocked-token-never-decoded-for-real", db=db)

    assert result is user


async def test_require_role_rejects_mismatched_role() -> None:
    teacher = _make_user(role=UserRole.TEACHER, is_active=True)
    dependency = require_role(UserRole.STUDENT)

    with pytest.raises(HTTPException) as exc_info:
        await dependency(current_user=teacher)

    assert exc_info.value.status_code == 403


async def test_require_role_allows_matching_role() -> None:
    student = _make_user(role=UserRole.STUDENT, is_active=True)
    dependency = require_role(UserRole.STUDENT)

    result = await dependency(current_user=student)

    assert result is student


# --- require_active_role / get_current_active_user ---------------------------------
# ACCOUNT_ACTIVATION_IMPLEMENTATION_REPORT.md -- `require_role`/`get_current_user`
# above are UNCHANGED and remain in use, verbatim, for the ~8 AI Speaking
# Partner endpoints (the one explicit exception to this policy). Every other
# full Student/Teacher feature uses the activation-aware pair tested here.


async def test_require_active_role_rejects_pending_student() -> None:
    pending_student = _make_user(
        role=UserRole.STUDENT, is_active=True, account_status=AccountStatus.PENDING_ACTIVATION
    )
    dependency = require_active_role(UserRole.STUDENT)

    with pytest.raises(HTTPException) as exc_info:
        await dependency(current_user=pending_student)

    assert exc_info.value.status_code == 403


async def test_require_active_role_rejects_pending_teacher() -> None:
    pending_teacher = _make_user(
        role=UserRole.TEACHER, is_active=True, account_status=AccountStatus.PENDING_ACTIVATION
    )
    dependency = require_active_role(UserRole.TEACHER)

    with pytest.raises(HTTPException) as exc_info:
        await dependency(current_user=pending_teacher)

    assert exc_info.value.status_code == 403


async def test_require_active_role_allows_activated_student() -> None:
    active_student = _make_user(
        role=UserRole.STUDENT, is_active=True, account_status=AccountStatus.ACTIVE
    )
    dependency = require_active_role(UserRole.STUDENT)

    result = await dependency(current_user=active_student)

    assert result is active_student


async def test_require_active_role_allows_activated_teacher() -> None:
    active_teacher = _make_user(
        role=UserRole.TEACHER, is_active=True, account_status=AccountStatus.ACTIVE
    )
    dependency = require_active_role(UserRole.TEACHER)

    result = await dependency(current_user=active_teacher)

    assert result is active_teacher


async def test_require_active_role_never_gates_admin_regardless_of_account_status() -> None:
    """An Admin account is never "pending" in any meaningful sense -- this
    must pass even if account_status were somehow PENDING_ACTIVATION."""
    admin = _make_user(
        role=UserRole.ADMIN, is_active=True, account_status=AccountStatus.PENDING_ACTIVATION
    )
    dependency = require_active_role(UserRole.ADMIN)

    result = await dependency(current_user=admin)

    assert result is admin


async def test_require_active_role_still_checks_role_before_activation() -> None:
    """A pending STUDENT hitting a TEACHER-only endpoint must get the plain
    "wrong role" 403, not be misled into thinking the role itself was fine
    and only activation was the blocker."""
    pending_student = _make_user(
        role=UserRole.STUDENT, is_active=True, account_status=AccountStatus.PENDING_ACTIVATION
    )
    dependency = require_active_role(UserRole.TEACHER, UserRole.ADMIN)

    with pytest.raises(HTTPException) as exc_info:
        await dependency(current_user=pending_student)

    assert exc_info.value.status_code == 403
    assert "quyền thực hiện" in exc_info.value.detail  # the role message, not the activation one


async def test_get_current_active_user_rejects_pending_account() -> None:
    pending_teacher = _make_user(
        role=UserRole.TEACHER, is_active=True, account_status=AccountStatus.PENDING_ACTIVATION
    )

    with pytest.raises(HTTPException) as exc_info:
        await get_current_active_user(current_user=pending_teacher)

    assert exc_info.value.status_code == 403


async def test_get_current_active_user_allows_activated_account() -> None:
    active_student = _make_user(
        role=UserRole.STUDENT, is_active=True, account_status=AccountStatus.ACTIVE
    )

    result = await get_current_active_user(current_user=active_student)

    assert result is active_student
