import uuid
from datetime import datetime
from typing import Literal

from pydantic import ConfigDict, EmailStr, Field, computed_field
from pydantic.alias_generators import to_camel

from app.core.account_protection import is_deletion_protected, is_primary_admin
from app.models.enums import AccountStatus, SupportRequestStatus, UserRole
from app.schemas.common import CamelModel
from app.schemas.speaking_content import PageInfoOut


class AdminUserOut(CamelModel):
    id: uuid.UUID
    email: EmailStr
    full_name: str
    role: UserRole
    avatar_url: str | None = None
    is_active: bool
    account_status: AccountStatus
    created_at: datetime

    @computed_field(alias="deletionProtected")  # type: ignore[prop-decorator]
    @property
    def deletion_protected(self) -> bool:
        """One of the 4 protected accounts (display hint only; the API and the database function refuse them independently)."""
        return is_deletion_protected(str(self.email))

    @computed_field(alias="primaryAdmin")  # type: ignore[prop-decorator]
    @property
    def primary_admin(self) -> bool:
        """The Primary Admin (display hint only: the service refuses Khóa / Hạn chế / role change and deletion independently)."""
        return is_primary_admin(str(self.email))


class AdminUserListOut(CamelModel):
    items: list[AdminUserOut]
    page_info: PageInfoOut


class AdminUserUpdate(CamelModel):
    full_name: str | None = None
    role: UserRole | None = None
    is_active: bool | None = None
    account_status: AccountStatus | None = None


class AdminUserCreate(CamelModel):
    """The only way to create an Admin account. Student/Teacher can also
    self-register (POST /auth/register, PENDING_ACTIVATION); an account
    created here by an Admin instead starts ACTIVE immediately (see
    admin_service.create_user)."""

    email: EmailStr
    password: str = Field(min_length=8)
    full_name: str
    role: UserRole


class AdminStatsOut(CamelModel):
    total_users: int
    total_students: int
    total_teachers: int
    total_admins: int
    active_users: int
    inactive_users: int
    pending_activation_users: int
    total_courses: int
    total_lessons: int
    total_enrollments: int
    total_assignments: int
    total_submissions: int
    total_graded_submissions: int
    total_speaking_submissions: int
    total_chat_sessions: int
    open_support_requests: int


class AdminSupportRequestOut(CamelModel):
    id: uuid.UUID
    user_id: uuid.UUID
    user_full_name: str
    user_email: EmailStr | None = None   # None: the requester's login identity was archived (history kept, e-mail sealed)
    lesson_id: uuid.UUID | None = None
    lesson_title: str | None = None
    slide_page_id: uuid.UUID | None = None
    message: str
    status: SupportRequestStatus
    created_at: datetime


class AdminSupportRequestListOut(CamelModel):
    items: list[AdminSupportRequestOut]
    page_info: PageInfoOut


class AdminDailyPointOut(CamelModel):
    date: str  # ISO date (UTC), e.g. "2026-11-03"
    value: int


class AdminUserGrowthPointOut(CamelModel):
    date: str
    new_users: int
    cumulative_users: int


class AdminActivityPointOut(CamelModel):
    date: str
    lesson_completions: int
    submissions: int
    chat_questions: int
    speaking_sessions: int


class AdminLabelCountOut(CamelModel):
    key: str
    count: int


class AdminTimeSeriesOut(CamelModel):
    """Read-only chart data for the Admin dashboard. Every number is computed
    from existing rows (users.created_at, progress.completed_at,
    submissions.submitted_at, chat_messages.created_at,
    speaking_sessions.created_at) -- nothing is stored or estimated. Dates are
    UTC calendar days; days with no rows are returned as 0."""

    days: int
    user_growth: list[AdminUserGrowthPointOut]
    activity: list[AdminActivityPointOut]
    account_statuses: list[AdminLabelCountOut]
    roles: list[AdminLabelCountOut]
    course_levels: list[AdminLabelCountOut]


# --- Admin account deletion (owner decisions D1-D4; migration g5d0b2c4e6f8) -------------------------------------------
class AccountDeletionStatusOut(CamelModel):
    enabled: bool


class AccountDeletionCountsOut(CamelModel):
    allowed: dict[str, int]
    blocked: dict[str, int]


class AccountDeletionCheckOut(CamelModel):
    """Preview only (nothing is changed). `status` comes from the database function `admin_account_deletion_check`."""

    user_id: uuid.UUID
    email: str
    full_name: str
    role: UserRole
    status: Literal["eligible", "blocked", "protected"]
    reason_code: str
    message: str
    recommendation: str | None = None
    dependency_counts: AccountDeletionCountsOut
    allowed_deletion_categories: list[str]
    blocked_categories: list[str]


class AccountDeletionRequest(CamelModel):
    """`confirm_email` must equal the account e-mail exactly (checked again by the database function); `operation_id` makes a retry idempotent."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")
    confirm_email: str = Field(min_length=1, max_length=320)
    operation_id: uuid.UUID


class AccountDeletionResultOut(CamelModel):
    status: Literal["deleted"]
    user_id: uuid.UUID
    operation_id: uuid.UUID
    deleted_counts: dict[str, int]
    replayed: bool
    message: str


class AccountArchiveResultOut(CamelModel):
    """Login identity archived (migration i7f2d4e6a8b0): the account can no longer authenticate; every historical row is kept and stays
    attributed to the same principal id. `already_archived` = a repeated request for an identity archived earlier (idempotent)."""

    status: Literal["archived", "already_archived"]
    user_id: uuid.UUID
    operation_id: uuid.UUID
    replayed: bool
    sessions_revoked: bool
    message: str


class ArchivedIdentityOut(CamelModel):
    """An archived (non-login) historical identity. Never carries the old e-mail: see the provenance endpoint (Admin only)."""

    principal_id: uuid.UUID
    original_role: str
    display_label: str
    archived_at: datetime
    archived_via: str


class ArchivedIdentityListOut(CamelModel):
    items: list[ArchivedIdentityOut]
    total: int


class ArchivedIdentityProvenanceOut(CamelModel):
    principal_id: uuid.UUID
    original_role: str
    display_label: str
    archived_at: datetime
    archived_via: str
    archived_by: uuid.UUID | None = None
    email: str
    full_name: str
    account_created_at: datetime
