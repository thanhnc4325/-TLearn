"""Round 17: Admin management of the per-user daily AI request limit (Requirements §2.3 and §7: "giới hạn số lượng câu hỏi/ngày cho mỗi học viên (config được ở Admin)").

* ONE limit, shared by every AI feature that counts against the daily quota (AI tutor, writing grading, speaking evaluation, speaking partner
  conversations and their evaluation, Admin AI test calls) - that is how the quota has always worked (one Redis counter per user per day).
  No per-role or per-feature policy is invented here.
* The history is append-only (ai_daily_limit_settings); the newest row is effective; a NULL limit = back to the environment default.
* Effective immediately for every process: the new value is published to the shared Redis cache with a seq compare-and-set.
* Usage statistics are aggregate only (counts), never per-user identities.
"""
import uuid
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import rate_limit
from app.core.config import get_settings
from app.models.ai_limits import AiDailyLimitSetting
from app.models.identity import ARCHIVED_LABEL_FALLBACK, ArchivedIdentity
from app.models.user import User

MIN_LIMIT = 1
MAX_LIMIT = 1000
HISTORY_LIMIT = 50

# Features that charge the shared daily counter (call sites of check_and_increment_ai_quota). Shown to the Admin so the scope of the limit is explicit.
COUNTED_FEATURES = [
    {"key": "ai_tutor", "label": "Trợ giảng AI (mỗi câu hỏi)"},
    {"key": "writing_grading", "label": "Chấm bài viết bằng AI (mỗi bài nộp)"},
    {"key": "speaking_evaluation", "label": "Chấm bài nói bằng AI (mỗi bài nộp)"},
    {"key": "speaking_partner", "label": "Luyện nói với AI (mỗi lượt hội thoại và đánh giá phiên)"},
    {"key": "admin_ai_test", "label": "Thử nghiệm AI của Admin"},
]


def _next_reset(now: datetime) -> datetime:
    tz_name = get_settings().ai_quota_timezone
    tz = UTC if tz_name.upper() == "UTC" else ZoneInfo(tz_name)
    local = now.astimezone(tz)
    return datetime.combine(local.date() + timedelta(days=1), time.min, tzinfo=tz).astimezone(UTC)


async def _usage_today(limit: int) -> dict:
    """Aggregate counts from the quota counters of the current day (no identities)."""
    day = rate_limit.quota_day().isoformat()
    redis = rate_limit.get_redis()
    users = total = at_limit = 0
    try:
        async for key in redis.scan_iter(match=f"ai_quota:*:{day}", count=500):
            value = await redis.get(key)
            used = int(value or 0)
            if used <= 0:
                continue
            users += 1
            total += min(used, limit)  # the counter also counts refused attempts above the limit; those were never served
            if used >= limit:
                at_limit += 1
    except Exception:  # noqa: BLE001 -- statistics are optional; the page says so
        return {"available": False, "day": day}
    return {"available": True, "day": day, "usersWithUsage": users, "requestsCounted": total, "usersAtLimit": at_limit}


async def get_config(db: AsyncSession) -> dict:
    settings = get_settings()
    rows = (await db.execute(
        select(AiDailyLimitSetting, User.email, func.coalesce(User.full_name, ArchivedIdentity.display_label, ARCHIVED_LABEL_FALLBACK))
        .outerjoin(User, User.id == AiDailyLimitSetting.changed_by)
        .outerjoin(ArchivedIdentity, ArchivedIdentity.principal_id == AiDailyLimitSetting.changed_by)   # archived Admins keep their history
        .order_by(AiDailyLimitSetting.seq.desc())
        .limit(HISTORY_LIMIT)
    )).all()
    latest = rows[0][0] if rows else None
    stored_limit = latest.daily_limit if latest is not None else None
    effective_from_db = stored_limit if stored_limit is not None else settings.max_ai_requests_per_day_per_user
    try:
        enforced = await rate_limit.get_effective_daily_limit()
    except Exception:  # noqa: BLE001
        enforced = None
    now = datetime.now(UTC)
    return {
        "effectiveLimit": effective_from_db,
        "enforcedLimit": enforced,
        "source": "admin" if stored_limit is not None else "environment",
        "environmentDefault": settings.max_ai_requests_per_day_per_user,
        "minLimit": MIN_LIMIT,
        "maxLimit": MAX_LIMIT,
        "scope": "per_user_per_day_all_ai_features",
        "countedFeatures": COUNTED_FEATURES,
        "timezone": settings.ai_quota_timezone,
        "nextResetAt": _next_reset(now).isoformat(),
        "usageToday": await _usage_today(effective_from_db),
        "history": [
            {
                "id": str(r.id), "seq": r.seq, "dailyLimit": r.daily_limit, "reason": r.reason, "createdAt": r.created_at.isoformat(),
                "changedBy": {"email": email, "fullName": full_name},
            }
            for r, email, full_name in rows
        ],
    }


async def set_limit(db: AsyncSession, *, admin: User, daily_limit: int | None, reason: str) -> dict:
    reason = (reason or "").strip()
    if len(reason) < 5 or len(reason) > 500:
        raise HTTPException(status_code=422, detail="Lý do thay đổi phải dài từ 5 đến 500 ký tự.")
    if daily_limit is not None and not (MIN_LIMIT <= daily_limit <= MAX_LIMIT):
        raise HTTPException(status_code=422, detail=f"Giới hạn phải nằm trong khoảng {MIN_LIMIT}–{MAX_LIMIT} yêu cầu/ngày.")
    row = AiDailyLimitSetting(id=uuid.uuid4(), daily_limit=daily_limit, changed_by=admin.id, reason=reason)
    db.add(row)
    await db.commit()  # one INSERT in one transaction: the change is atomic; ordering comes from the database identity `seq`
    await db.refresh(row)
    effective = daily_limit if daily_limit is not None else get_settings().max_ai_requests_per_day_per_user
    try:
        await rate_limit.publish_effective_limit(row.seq, effective)
        published = True
    except Exception:  # noqa: BLE001 -- the database row is the source of truth; the cache expires within its TTL
        published = False
    if not published:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "Đã lưu giới hạn mới nhưng chưa thể cập nhật bộ nhớ đệm Redis; giới hạn mới sẽ có hiệu lực "
                f"trong tối đa {rate_limit.EFFECTIVE_LIMIT_CACHE_TTL_SECONDS} giây."
            ),
        )
    return await get_config(db)
