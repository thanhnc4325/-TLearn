import uuid
from datetime import UTC, date, datetime, timedelta
from math import ceil

from fastapi import HTTPException, status
from sqlalchemy import cast, Date, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.account_protection import is_primary_admin
from app.models.assignment import Assignment, GradingResult, Submission
from app.models.analytics import Progress
from app.models.chat import ChatMessage, ChatSession
from app.models.course import Course, Enrollment
from app.models.identity import ArchivedIdentity
from app.models.enums import (
    AccountStatus,
    ChatRole,
    ProgressStatus,
    SubmissionStatus,
    SupportRequestStatus,
    UserRole,
)
from app.models.lesson import Lesson
from app.models.speaking import SpeakingSession, SpeakingSubmission
from app.models.support import SupportRequest
from app.models.user import User
from app.schemas.admin import (
    AdminActivityPointOut,
    AdminLabelCountOut,
    AdminStatsOut,
    AdminTimeSeriesOut,
    AdminUserGrowthPointOut,
    AdminSupportRequestListOut,
    AdminSupportRequestOut,
    AdminUserCreate,
    AdminUserListOut,
    AdminUserOut,
    AdminUserUpdate,
)
from app.schemas.speaking_content import PageInfoOut
from app.services import account_audit, auth_service
from app.services.identity_display import label_or_fallback

# "Last active admin" safety net (Requirements §2.3 / task Part 2.3): an
# update that would leave zero active admins is rejected outright, whether
# it demotes the role away from ADMIN or flips is_active to False on the
# last one — this is the one guard that must hold regardless of who issues
# the request, including an admin acting on their own account.
async def _assert_not_last_active_admin(
    db: AsyncSession, *, target: User, will_still_be_active_admin: bool
) -> None:
    if target.role != UserRole.ADMIN or will_still_be_active_admin:
        return
    other_active_admins = await db.scalar(
        select(func.count())
        .select_from(User)
        .where(User.role == UserRole.ADMIN, User.is_active.is_(True), User.id != target.id)
    )
    if not other_active_admins:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Không thể thực hiện: đây là quản trị viên đang hoạt động cuối cùng của hệ thống.",
        )


async def list_users(
    db: AsyncSession,
    *,
    search: str | None,
    role: UserRole | None,
    is_active: bool | None,
    account_status: AccountStatus | None,
    page: int,
    page_size: int,
) -> AdminUserListOut:
    query = select(User)
    count_query = select(func.count()).select_from(User)

    if search:
        pattern = f"%{search.strip()}%"
        clause = or_(User.email.ilike(pattern), User.full_name.ilike(pattern))
        query = query.where(clause)
        count_query = count_query.where(clause)
    if role is not None:
        query = query.where(User.role == role)
        count_query = count_query.where(User.role == role)
    if is_active is not None:
        query = query.where(User.is_active == is_active)
        count_query = count_query.where(User.is_active == is_active)
    if account_status is not None:
        query = query.where(User.account_status == account_status)
        count_query = count_query.where(User.account_status == account_status)

    total_items = await db.scalar(count_query) or 0
    result = await db.execute(
        query.order_by(User.created_at.desc()).offset((page - 1) * page_size).limit(page_size)
    )
    users = result.scalars().all()

    return AdminUserListOut(
        items=[AdminUserOut.model_validate(u) for u in users],
        pageInfo=PageInfoOut(
            page=page,
            pageSize=page_size,
            totalItems=total_items,
            totalPages=max(1, ceil(total_items / page_size)),
        ),
    )


async def create_user(db: AsyncSession, *, payload: AdminUserCreate, actor: User | None = None, request_id: str | None = None) -> User:
    # Admin-created accounts are vouched for by the Admin directly -- ACTIVE
    # immediately, never PENDING_ACTIVATION (that is only for self-registration,
    # see auth_service.register_user's own docstring).
    return await auth_service.register_user(
        db,
        email=payload.email,
        password=payload.password,
        full_name=payload.full_name,
        role=payload.role,
        account_status=AccountStatus.ACTIVE,
        audit_actor_id=actor.id if actor else None,
        audit_origin="admin_api" if actor else None,
        request_id=request_id,
    )


async def get_user(db: AsyncSession, *, user_id: uuid.UUID) -> User:
    user = await db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy người dùng.")
    return user


PRIMARY_ADMIN_LOCKED = "Không thể thực hiện: đây là tài khoản quản trị chính (Primary Admin). Không thể khóa, hạn chế hoặc đổi vai trò tài khoản này."


def _assert_primary_admin_unchanged(user: User, payload: AdminUserUpdate) -> None:
    """Primary Admin protection (owner policy 2026-12-07): no Admin can demote, deactivate (Khóa) or restrict it, whatever the UI shows.
    A no-op value (the same role / active / status it already has) is accepted; the display name may still be edited."""
    if not is_primary_admin(user.email):
        return
    if (
        (payload.role is not None and payload.role != user.role)
        or (payload.is_active is not None and payload.is_active != user.is_active)
        or (payload.account_status is not None and payload.account_status != user.account_status)
    ):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=PRIMARY_ADMIN_LOCKED)  # same shape as the last-admin rule


async def update_user(
    db: AsyncSession, *, user_id: uuid.UUID, payload: AdminUserUpdate,
    actor: User | None = None, request_id: str | None = None,
) -> User:
    """`actor` / `request_id` (final security remediation G-06): the database trigger records every role / activation / status change with
    this actor and correlation id; a refused change (Primary Admin, last active Admin) is recorded as `refused`. Without an actor the change
    is still recorded, as `unattributed`."""
    # plain id captured NOW: the rollback below expires every ORM object of this session (the current user included), and reading
    # `actor.id` afterwards would lazy-load outside the greenlet (MissingGreenlet -> HTTP 500 instead of the 400 refusal)
    actor_id = actor.id if actor is not None else None
    user = await get_user(db, user_id=user_id)
    try:
        _assert_primary_admin_unchanged(user, payload)
        next_role = payload.role if payload.role is not None else user.role
        next_active = payload.is_active if payload.is_active is not None else user.is_active
        will_still_be_active_admin = next_role == UserRole.ADMIN and next_active
        await _assert_not_last_active_admin(
            db, target=user, will_still_be_active_admin=will_still_be_active_admin
        )
    except HTTPException as exc:
        if actor_id is not None:
            await db.rollback()
            await account_audit.record_refusal(
                db, actor_id=actor_id, target_id=user_id, action="account_update",
                reason_code="PRIMARY_ADMIN_LOCKED" if exc.detail == PRIMARY_ADMIN_LOCKED else "LAST_ACTIVE_ADMIN",
                request_id=request_id,
            )
        raise

    # BEFORE any attribute changes: an autoflush would otherwise send the UPDATE (and fire the audit trigger) before the context is set
    await account_audit.set_context(db, actor_id=actor_id, request_id=request_id, origin="admin_api" if actor_id else None)
    if payload.full_name is not None:
        user.full_name = payload.full_name
    if payload.role is not None:
        user.role = payload.role
    if payload.is_active is not None:
        user.is_active = payload.is_active
    if payload.account_status is not None:
        user.account_status = payload.account_status

    await db.commit()
    await db.refresh(user)
    return user


async def get_system_stats(db: AsyncSession) -> AdminStatsOut:
    async def count(query) -> int:
        return (await db.scalar(query)) or 0

    total_users = await count(select(func.count()).select_from(User))
    total_students = await count(
        select(func.count()).select_from(User).where(User.role == UserRole.STUDENT)
    )
    total_teachers = await count(
        select(func.count()).select_from(User).where(User.role == UserRole.TEACHER)
    )
    total_admins = await count(
        select(func.count()).select_from(User).where(User.role == UserRole.ADMIN)
    )
    active_users = await count(
        select(func.count()).select_from(User).where(User.is_active.is_(True))
    )
    pending_activation_users = await count(
        select(func.count())
        .select_from(User)
        .where(User.account_status == AccountStatus.PENDING_ACTIVATION)
    )

    return AdminStatsOut(
        totalUsers=total_users,
        totalStudents=total_students,
        totalTeachers=total_teachers,
        totalAdmins=total_admins,
        activeUsers=active_users,
        inactiveUsers=total_users - active_users,
        pendingActivationUsers=pending_activation_users,
        totalCourses=await count(select(func.count()).select_from(Course)),
        totalLessons=await count(select(func.count()).select_from(Lesson)),
        totalEnrollments=await count(select(func.count()).select_from(Enrollment)),
        totalAssignments=await count(select(func.count()).select_from(Assignment)),
        totalSubmissions=await count(select(func.count()).select_from(Submission)),
        totalGradedSubmissions=await count(
            select(func.count())
            .select_from(Submission)
            .where(Submission.status == SubmissionStatus.GRADED)
        ),
        totalSpeakingSubmissions=await count(select(func.count()).select_from(SpeakingSubmission)),
        totalChatSessions=await count(select(func.count()).select_from(ChatSession)),
        openSupportRequests=await count(
            select(func.count())
            .select_from(SupportRequest)
            .where(SupportRequest.status == SupportRequestStatus.OPEN)
        ),
    )


async def list_support_requests(
    db: AsyncSession, *, status_filter: SupportRequestStatus | None, page: int, page_size: int
) -> AdminSupportRequestListOut:
    query = (
        select(SupportRequest, User, Lesson, ArchivedIdentity)
        .outerjoin(User, SupportRequest.user_id == User.id)
        .outerjoin(ArchivedIdentity, SupportRequest.user_id == ArchivedIdentity.principal_id)
        .outerjoin(Lesson, SupportRequest.lesson_id == Lesson.id)
    )
    count_query = select(func.count()).select_from(SupportRequest)
    if status_filter is not None:
        query = query.where(SupportRequest.status == status_filter)
        count_query = count_query.where(SupportRequest.status == status_filter)

    total_items = await db.scalar(count_query) or 0
    result = await db.execute(
        query.order_by(SupportRequest.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    rows = result.all()

    return AdminSupportRequestListOut(
        items=[
            AdminSupportRequestOut(
                id=req.id,
                userId=req.user_id,
                userFullName=user.full_name if user is not None else label_or_fallback(archived),
                userEmail=user.email if user is not None else None,
                lessonId=req.lesson_id,
                lessonTitle=lesson.title if lesson else None,
                slidePageId=req.slide_page_id,
                message=req.message,
                status=req.status,
                createdAt=req.created_at,
            )
            for req, user, lesson, archived in rows
        ],
        pageInfo=PageInfoOut(
            page=page,
            pageSize=page_size,
            totalItems=total_items,
            totalPages=max(1, ceil(total_items / page_size)),
        ),
    )


async def get_support_request_detail(
    db: AsyncSession, *, request_id: uuid.UUID
) -> AdminSupportRequestOut:
    result = await db.execute(
        select(SupportRequest, User, Lesson, ArchivedIdentity)
        .outerjoin(User, SupportRequest.user_id == User.id)
        .outerjoin(ArchivedIdentity, SupportRequest.user_id == ArchivedIdentity.principal_id)
        .outerjoin(Lesson, SupportRequest.lesson_id == Lesson.id)
        .where(SupportRequest.id == request_id)
    )
    row = result.first()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy yêu cầu hỗ trợ."
        )
    req, user, lesson, archived = row
    return AdminSupportRequestOut(
        id=req.id,
        userId=req.user_id,
        userFullName=user.full_name if user is not None else label_or_fallback(archived),
        userEmail=user.email if user is not None else None,
        lessonId=req.lesson_id,
        lessonTitle=lesson.title if lesson else None,
        slidePageId=req.slide_page_id,
        message=req.message,
        status=req.status,
        createdAt=req.created_at,
    )


async def resolve_support_request(
    db: AsyncSession, *, request_id: uuid.UUID
) -> AdminSupportRequestOut:
    req = await db.get(SupportRequest, request_id)
    if req is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy yêu cầu hỗ trợ."
        )
    req.status = SupportRequestStatus.RESOLVED
    await db.commit()
    return await get_support_request_detail(db, request_id=request_id)


async def get_timeseries(db: AsyncSession, *, days: int) -> AdminTimeSeriesOut:
    """Read-only aggregates for the dashboard charts (see AdminTimeSeriesOut)."""
    today = datetime.now(UTC).date()
    start = today - timedelta(days=days - 1)
    start_dt = datetime(start.year, start.month, start.day, tzinfo=UTC)
    all_days = [start + timedelta(days=i) for i in range(days)]

    async def per_day(ts_col, *where) -> dict[date, int]:
        day = cast(func.timezone("UTC", ts_col), Date)
        rows = await db.execute(
            select(day, func.count()).where(ts_col >= start_dt, *where).group_by(day)
        )
        return {d: c for d, c in rows.all()}

    new_users = await per_day(User.created_at)
    completions = await per_day(
        Progress.completed_at, Progress.status == ProgressStatus.COMPLETED
    )
    submissions = await per_day(Submission.submitted_at)
    chat_questions = await per_day(ChatMessage.created_at, ChatMessage.role == ChatRole.USER)
    speaking = await per_day(SpeakingSession.created_at)

    baseline = (
        await db.scalar(select(func.count()).select_from(User).where(User.created_at < start_dt))
    ) or 0
    cumulative = baseline
    growth: list[AdminUserGrowthPointOut] = []
    activity: list[AdminActivityPointOut] = []
    for d in all_days:
        cumulative += new_users.get(d, 0)
        iso = d.isoformat()
        growth.append(
            AdminUserGrowthPointOut(
                date=iso, new_users=new_users.get(d, 0), cumulative_users=cumulative
            )
        )
        activity.append(
            AdminActivityPointOut(
                date=iso,
                lesson_completions=completions.get(d, 0),
                submissions=submissions.get(d, 0),
                chat_questions=chat_questions.get(d, 0),
                speaking_sessions=speaking.get(d, 0),
            )
        )

    async def grouped(col) -> list[AdminLabelCountOut]:
        rows = await db.execute(select(col, func.count()).group_by(col).order_by(col))
        return [
            AdminLabelCountOut(key=getattr(k, "value", str(k)), count=c) for k, c in rows.all()
        ]

    return AdminTimeSeriesOut(
        days=days,
        user_growth=growth,
        activity=activity,
        account_statuses=await grouped(User.account_status),
        roles=await grouped(User.role),
        course_levels=await grouped(Course.level),
    )
