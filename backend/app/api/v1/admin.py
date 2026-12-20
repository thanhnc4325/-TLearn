import logging
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_current_user, require_active_role, require_role
from app.db.session import get_db
from app.models.enums import AccountStatus, SupportRequestStatus, UserRole
from app.models.user import User
from app.schemas.admin import (
    AccountArchiveResultOut,
    AccountDeletionCheckOut,
    AccountDeletionRequest,
    AccountDeletionResultOut,
    AccountDeletionStatusOut,
    AdminStatsOut,
    AdminTimeSeriesOut,
    AdminSupportRequestListOut,
    AdminSupportRequestOut,
    AdminUserCreate,
    AdminUserListOut,
    AdminUserOut,
    AdminUserUpdate,
    ArchivedIdentityListOut,
    ArchivedIdentityProvenanceOut,
)
from app.services import account_audit, account_deletion_service, admin_service, ai_limit_service

router = APIRouter(prefix="/admin", tags=["admin"])


@router.get("/users", response_model=AdminUserListOut)
async def list_users(
    search: str | None = Query(default=None),
    role: UserRole | None = Query(default=None),
    is_active: bool | None = Query(default=None),
    account_status: AccountStatus | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(require_role(UserRole.ADMIN)),
) -> AdminUserListOut:
    return await admin_service.list_users(
        db,
        search=search,
        role=role,
        is_active=is_active,
        account_status=account_status,
        page=page,
        page_size=page_size,
    )


@router.post("/users", response_model=AdminUserOut)
async def create_user(
    payload: AdminUserCreate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(require_role(UserRole.ADMIN)),
) -> AdminUserOut:
    user = await admin_service.create_user(db, payload=payload, actor=_current_user, request_id=account_audit.request_id_from(request))
    return AdminUserOut.model_validate(user)


@router.get("/users/{user_id}", response_model=AdminUserOut)
async def get_user(
    user_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(require_role(UserRole.ADMIN)),
) -> AdminUserOut:
    user = await admin_service.get_user(db, user_id=user_id)
    return AdminUserOut.model_validate(user)


@router.patch("/users/{user_id}", response_model=AdminUserOut)
async def update_user(
    user_id: uuid.UUID,
    payload: AdminUserUpdate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(require_role(UserRole.ADMIN)),
) -> AdminUserOut:
    user = await admin_service.update_user(
        db, user_id=user_id, payload=payload, actor=_current_user, request_id=account_audit.request_id_from(request)
    )
    return AdminUserOut.model_validate(user)


# --- Admin account deletion (owner decisions D1-D6, 2026-12-07; migration g5d0b2c4e6f8) -------------------------------
# Admin-only. The database functions are the enforcement boundary (protected accounts, D3 allowlist, fail-closed dependency gate,
# exact e-mail, locking, audit); these routes only relay. OFF unless ADMIN_ACCOUNT_DELETION_ENABLED=true (404 feature_disabled).
_deletion_log = logging.getLogger("tlearn.admin.account_deletion")


async def require_deletion_admin(request: Request, current_user: User = Depends(get_current_user)) -> User:
    """Same rule and same 403 as `require_role(UserRole.ADMIN)`, plus a trace of every non-Admin attempt (user id, role, method, route template
    only: no e-mail, token or body). The audit table cannot hold these rows: its actor must be an active Admin."""
    if current_user.role != UserRole.ADMIN:
        route = getattr(request.scope.get("route"), "path", "?")
        _deletion_log.warning(
            "account_deletion_forbidden user_id=%s role=%s method=%s route=%s",
            current_user.id, getattr(current_user.role, "value", current_user.role), request.method, route,
        )
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Bạn không có quyền thực hiện hành động này.")
    return current_user


@router.get("/account-deletion/status", response_model=AccountDeletionStatusOut)
async def get_account_deletion_status(
    _current_user: User = Depends(require_deletion_admin),
) -> AccountDeletionStatusOut:
    return account_deletion_service.status_out()


@router.post("/users/{user_id}/deletion-check", response_model=AccountDeletionCheckOut)
async def check_user_deletion(
    user_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_deletion_admin),
) -> AccountDeletionCheckOut:
    return await account_deletion_service.check(db, actor=current_user, user_id=user_id)


@router.delete("/users/{user_id}", response_model=AccountDeletionResultOut)
async def delete_user(
    user_id: uuid.UUID,
    payload: AccountDeletionRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_deletion_admin),
) -> AccountDeletionResultOut:
    return await account_deletion_service.delete(
        db, actor=current_user, user_id=user_id, confirm_email=payload.confirm_email, operation_id=payload.operation_id
    )


# --- Login identity archival (migration i7f2d4e6a8b0, owner directive 2026-12-08) ----------------------------------------------------
# For accounts whose history must be kept: removes the LOGIN identity only (the database function seals the contact data, retires the e-mail,
# invalidates reset tokens); every historical row stays attributed to the same principal id. Same Admin rule, flag and refusals as deletion.
@router.post("/users/{user_id}/archive", response_model=AccountArchiveResultOut)
async def archive_user(
    user_id: uuid.UUID,
    payload: AccountDeletionRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_deletion_admin),
) -> AccountArchiveResultOut:
    return await account_deletion_service.archive(
        db, actor=current_user, user_id=user_id, confirm_email=payload.confirm_email, operation_id=payload.operation_id
    )


@router.get("/archived-identities", response_model=ArchivedIdentityListOut)
async def list_archived_identities(
    limit: int = Query(default=200, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(require_deletion_admin),
) -> ArchivedIdentityListOut:
    return await account_deletion_service.list_archived(db, limit=limit)


@router.get("/archived-identities/{principal_id}/provenance", response_model=ArchivedIdentityProvenanceOut)
async def get_archived_identity_provenance(
    principal_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_deletion_admin),
) -> ArchivedIdentityProvenanceOut:
    return await account_deletion_service.provenance(db, actor=current_user, principal_id=principal_id)


@router.get("/stats", response_model=AdminStatsOut)
async def get_stats(
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(require_role(UserRole.ADMIN)),
) -> AdminStatsOut:
    return await admin_service.get_system_stats(db)


@router.get("/stats/timeseries", response_model=AdminTimeSeriesOut)
async def get_stats_timeseries(
    days: int = Query(default=30, ge=7, le=180),
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(require_role(UserRole.ADMIN)),
) -> AdminTimeSeriesOut:
    return await admin_service.get_timeseries(db, days=days)


@router.get("/support-requests", response_model=AdminSupportRequestListOut)
async def list_support_requests(
    status: SupportRequestStatus | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(require_role(UserRole.ADMIN)),
) -> AdminSupportRequestListOut:
    return await admin_service.list_support_requests(
        db, status_filter=status, page=page, page_size=page_size
    )


@router.patch("/support-requests/{request_id}/resolve", response_model=AdminSupportRequestOut)
async def resolve_support_request(
    request_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    _current_user: User = Depends(require_role(UserRole.ADMIN)),
) -> AdminSupportRequestOut:
    return await admin_service.resolve_support_request(db, request_id=request_id)


# --- Round 17: daily AI request limit (Requirements §2.3 / §7) ---------------------------------------------------
class AiDailyLimitUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True, alias_generator=to_camel)
    # None = return to the environment default (MAX_AI_REQUESTS_PER_DAY_PER_USER)
    daily_limit: int | None = Field(default=None)
    reason: str = Field(min_length=1, max_length=500)


@router.get("/ai-limits")
async def get_ai_daily_limit(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_active_role(UserRole.ADMIN)),
) -> dict:
    return await ai_limit_service.get_config(db)


@router.put("/ai-limits")
async def set_ai_daily_limit(
    payload: AiDailyLimitUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_active_role(UserRole.ADMIN)),
) -> dict:
    return await ai_limit_service.set_limit(db, admin=current_user, daily_limit=payload.daily_limit, reason=payload.reason)
