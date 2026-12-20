import asyncio
import hashlib
import logging
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

from fastapi import HTTPException, Request, status
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import get_settings

settings = get_settings()
logger = logging.getLogger("tlearn.rate_limit")

_redis: Redis | None = None


def get_redis() -> Redis:
    global _redis
    if _redis is None:
        _redis = Redis.from_url(settings.redis_connection_url, decode_responses=True)
    return _redis


def quota_day(now: datetime | None = None) -> date:
    """The quota day in the configured timezone (Round 17: explicit; "UTC" = the previous container-local behaviour)."""
    tz_name = settings.ai_quota_timezone
    now = now or datetime.now(UTC)
    if tz_name.upper() == "UTC":
        return now.astimezone(UTC).date()
    return now.astimezone(ZoneInfo(tz_name)).date()


def _quota_key(user_id: str) -> str:
    return f"ai_quota:{user_id}:{quota_day().isoformat()}"


# --- Effective daily limit (Round 17) ------------------------------------------
# The limit an Admin chose is stored append-only in ai_daily_limit_settings (newest `seq` wins; NULL = the
# environment default). Every process (API and worker) reads it through a shared Redis cache "seq:limit" with a short
# TTL; writers and readers publish with a compare-and-set on `seq`, so an older value can never overwrite a newer one.
EFFECTIVE_LIMIT_CACHE_KEY = "ai_quota:effective_limit"
EFFECTIVE_LIMIT_CACHE_TTL_SECONDS = 60
_PUBLISH_LIMIT_LUA = """
local cur = redis.call('GET', KEYS[1])
if cur then
  local cur_seq = tonumber(string.match(cur, '^(-?%d+):'))
  if cur_seq and cur_seq > tonumber(ARGV[1]) then return 0 end
end
redis.call('SET', KEYS[1], ARGV[1] .. ':' .. ARGV[2], 'EX', tonumber(ARGV[3]))
return 1
"""


class QuotaUnavailableError(Exception):
    """The effective limit could not be determined (database unreachable). Fail closed: no AI request without accounting."""


async def _load_effective_limit_from_db() -> tuple[int, int]:
    """(seq, limit). seq 0 = no Admin setting. A database without the table (not migrated yet) has no Admin setting
    by definition -> the environment default; any other database error fails closed."""
    from sqlalchemy import text
    from sqlalchemy.exc import ProgrammingError

    from app.db.session import AsyncSessionLocal

    try:
        async with AsyncSessionLocal() as db:
            row = (await db.execute(text(
                "select seq, daily_limit from ai_daily_limit_settings order by seq desc limit 1"))).first()
    except ProgrammingError as exc:
        if "ai_daily_limit_settings" in str(exc) and "does not exist" in str(exc):
            return 0, settings.max_ai_requests_per_day_per_user
        raise QuotaUnavailableError("daily AI limit setting not readable") from exc
    except Exception as exc:  # noqa: BLE001
        raise QuotaUnavailableError("daily AI limit setting not readable") from exc
    if row is None:
        return 0, settings.max_ai_requests_per_day_per_user
    seq, limit = int(row[0]), row[1]
    return seq, (int(limit) if limit is not None else settings.max_ai_requests_per_day_per_user)


async def publish_effective_limit(seq: int, limit: int) -> None:
    await get_redis().eval(_PUBLISH_LIMIT_LUA, 1, EFFECTIVE_LIMIT_CACHE_KEY, str(seq), str(limit), str(EFFECTIVE_LIMIT_CACHE_TTL_SECONDS))


async def get_effective_daily_limit() -> int:
    """The per-user daily AI limit currently enforced (Admin setting, else the environment default)."""
    redis = get_redis()
    cached = await redis.get(EFFECTIVE_LIMIT_CACHE_KEY)
    if cached:
        try:
            return int(str(cached).split(":", 1)[1])
        except (IndexError, ValueError):
            pass
    seq, limit = await _load_effective_limit_from_db()
    try:
        await publish_effective_limit(seq, limit)
    except Exception:  # noqa: BLE001 -- the value is still correct; caching is an optimisation
        logger.warning("could not cache the effective daily AI limit")
    return limit


async def get_ai_quota_usage(user_id: str) -> tuple[int, int]:
    """Returns (used, limit)."""
    redis = get_redis()
    used = await redis.get(_quota_key(user_id))
    return int(used or 0), await get_effective_daily_limit()


# Atomic "decrement but never below zero" -- a single Lua call, so two concurrent
# refunds (or a refund racing an increment) can never drive the counter negative
# or lose an update, unlike a read-then-write from Python.
_REFUND_LUA = """
local v = tonumber(redis.call('GET', KEYS[1]))
if v and v > 0 then
  return redis.call('DECR', KEYS[1])
end
return -1
"""


async def check_and_increment_ai_quota(user_id: str) -> str:
    """Counts one AI request against today's quota and returns the exact Redis
    key that was charged (the "reservation"). Pass it to `refund_ai_quota` to
    give that single request back; the key is captured here, not recomputed
    later, so a refund after midnight still credits the day that was charged."""
    # Round 17: fail closed when the counter or the limit cannot be read -- no AI request runs without accounting.
    # (Before Round 17 a Redis outage surfaced as an unhandled 500; it is now an explicit 503.)
    try:
        limit = await get_effective_daily_limit()
        redis = get_redis()
        key = _quota_key(user_id)
        used = await redis.incr(key)
        if used == 1:
            await redis.expire(key, 86400)
    except (QuotaUnavailableError, RedisError, OSError) as exc:
        logger.warning("ai quota unavailable: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Không thể kiểm tra hạn mức AI lúc này. Vui lòng thử lại sau.",
        ) from exc

    if used > limit:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=(
                f"Bạn đã đạt giới hạn {limit} "
                "câu hỏi AI hôm nay. Vui lòng thử lại vào ngày mai."
            ),
        )
    return key


async def refund_ai_quota(reservation: str) -> bool:
    """Gives back ONE previously counted AI request (see
    `check_and_increment_ai_quota`). Callers must invoke it at most once per
    reservation and only for failures that are not the user's fault (provider
    outage, internal error) -- never for an over-limit rejection or an invalid
    request. Atomic and floored at zero. Returns True if a unit was returned.
    Never raises: a Redis problem here must not mask the original failure."""
    if not isinstance(reservation, str) or not reservation:
        return False
    try:
        result = await get_redis().eval(_REFUND_LUA, 1, reservation)
    except Exception:  # noqa: BLE001 -- best effort; the original error matters more
        return False
    return int(result) >= 0


# --- Auth endpoint rate limiting (Production Round 2) -------------------------
# Fixed-window counters in Redis. Identifiers (emails) are hashed so raw
# addresses are never stored as Redis keys. Fails OPEN on a Redis error: auth
# itself needs Redis, so this only avoids turning a transient Redis blip into a
# second, separate failure mode -- the error is logged.


def client_ip(request: Request) -> str:
    # Direct peer address only. X-Forwarded-For is NOT trusted here: without a
    # configured trusted proxy it is attacker-controlled. Behind Docker's bridge
    # every client may share the gateway IP, so per-IP limits are deliberately
    # generous and the per-email limit is the real brute-force guard.
    return request.client.host if request.client else "unknown"


def _rl_key(bucket: str, identifier: str) -> str:
    digest = hashlib.sha256(identifier.strip().lower().encode("utf-8")).hexdigest()[:32]
    return f"rl:{bucket}:{digest}"


# Round 17 closure (R17-D07): a bucket that guards an action which must never run unlimited (password-reset initiation and
# completion) is enforced with fail_closed=True. Then any Redis error, a Redis call slower than this bound, or a result that is
# not a valid counter refuses the request with 503 BEFORE the caller does any work. No in-memory fallback: it would not be
# shared between processes and would silently allow a bypass.
RATE_LIMIT_REDIS_TIMEOUT_SECONDS = 2.0


# R17-A01: count one hit and guarantee an expiry in ONE atomic script (single key, so cluster-safe).
#  * INCR creates the counter at 1 or increments it.
#  * The expiry is set only when the key has none (TTL -1). A running window is therefore never extended by later hits,
#    and a counter left without a TTL (the R17-A01 failure of the former INCR-then-EXPIRE sequence) is repaired on its next
#    hit without resetting its count.
#  * Returns {hits, ttl_seconds}. The caller validates both; anything else is treated as a limiter failure (fail closed or
#    fail open per bucket, exactly as for a Redis error). No counter is ever deleted or reset here.
_RATE_LIMIT_HIT_LUA = """
local hits = redis.call('INCR', KEYS[1])
local ttl = redis.call('TTL', KEYS[1])
if ttl < 0 then
  redis.call('EXPIRE', KEYS[1], ARGV[1])
  ttl = tonumber(ARGV[1])
end
return {hits, ttl}
"""


def _parse_hit_result(result: object) -> tuple[int, int]:
    """Validate the script reply. Raises ValueError for anything that is not [hits >= 1, ttl >= 0].
    ttl 0 is legitimate: Redis rounds TTL to whole seconds, so a live key in its last 500 ms reports 0."""
    if not isinstance(result, (list, tuple)) or len(result) != 2:
        raise ValueError("invalid rate-limit reply")
    hits, ttl = result
    if isinstance(hits, bool) or not isinstance(hits, int) or hits < 1:
        raise ValueError("invalid rate-limit counter")
    if isinstance(ttl, bool) or not isinstance(ttl, int) or ttl < 0:
        raise ValueError("invalid rate-limit expiry")
    return hits, ttl


class RateLimitUnavailableError(HTTPException):
    def __init__(self) -> None:
        super().__init__(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Chức năng này tạm thời không khả dụng. Vui lòng thử lại sau ít phút.",
            headers={"Retry-After": "60"},
        )


async def enforce_rate_limit(
    bucket: str, identifier: str, *, limit: int, window_seconds: int, fail_closed: bool = False
) -> None:
    """Counts one hit; raises 429 (with Retry-After) once `limit` is exceeded.
    fail_closed=False (default, Production Round 2): a Redis problem lets the request through (logged).
    fail_closed=True (Round 17 closure): a Redis problem, a timeout or an invalid counter raises RateLimitUnavailableError (503)."""
    key = _rl_key(bucket, identifier)

    async def _bounded(awaitable):
        return await asyncio.wait_for(awaitable, RATE_LIMIT_REDIS_TIMEOUT_SECONDS) if fail_closed else await awaitable

    try:
        if isinstance(window_seconds, bool) or not isinstance(window_seconds, int) or window_seconds < 1:
            raise ValueError("invalid rate-limit window")
        redis = get_redis()
        # R17-A01: one atomic server-side call (see _RATE_LIMIT_HIT_LUA). There is no window between the increment and the
        # expiry, and a counter that has no TTL (e.g. left by the former INCR-then-EXPIRE sequence) gets one on its next hit.
        result = await _bounded(redis.eval(_RATE_LIMIT_HIT_LUA, 1, key, str(window_seconds)))
        hits, ttl = _parse_hit_result(result)
        if hits <= limit:
            return
    except Exception as exc:  # noqa: BLE001 -- see module note above and the fail_closed note
        if fail_closed:
            # operational/security event: bucket name and error class only (never the identifier, e-mail or IP)
            logger.warning("rate limiter unavailable for bucket %s (%s): request REFUSED (fail closed)", bucket, type(exc).__name__)
            raise RateLimitUnavailableError() from None
        logger.warning("rate limiter unavailable for bucket %s", bucket)
        return
    retry_after = max(ttl, 1)  # ttl validated by _parse_hit_result (int >= 0)
    raise HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail="Bạn thao tác quá nhiều lần. Vui lòng thử lại sau ít phút.",
        headers={"Retry-After": str(retry_after)},
    )


async def clear_rate_limit(bucket: str, identifier: str) -> None:
    """Forget a counter (e.g. after a successful login). Never raises."""
    try:
        await get_redis().delete(_rl_key(bucket, identifier))
    except Exception:  # noqa: BLE001
        logger.warning("rate limiter unavailable clearing bucket %s", bucket)
