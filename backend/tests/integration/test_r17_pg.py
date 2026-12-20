"""Round 17 scratch-PostgreSQL tests (synthetic rows only; skipped unless TLEARN_SCRATCH_DB_TEST=1 on a scratch DB).

* Slide annotations: ownership (another Student = 404, nothing revealed), enrolment (403), Teacher refused, idempotent create, id conflict,
  soft delete, page clear, per-page cap, a replaced deck hides old annotations, and the database CHECK constraints.
* Admin daily AI limit: append-only history (UPDATE/DELETE refused by the trigger), newest row wins, CHECK constraints, the resolver reading
  the real table.
* Password reset: only the SHA-256 is stored, single use enforced by the database (also under a concurrent double redemption), expiry,
  a new request invalidates the previous link, no row for an unknown e-mail, sessions revoked, append-only audit without e-mail/token/IP.
"""
import asyncio
import hashlib
import json
import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core import rate_limit
from app.core.config import get_settings
from app.core.security import verify_password
from app.models.auth_security import AuthSecurityEvent, PasswordResetToken
from app.models.course import Course, Enrollment
from app.models.enums import CourseLevel, SlideDeckStatus, SlideFileType, UserRole
from app.models.lesson import Lesson, SlideAnnotation, SlideDeck, SlidePage
from app.services import ai_limit_service, annotation_service, auth_service


# ---------------------------------------------------------------------------------------------------------- helpers
async def _lesson_with_deck(db, make_user, pages=3):
    teacher = await make_user(UserRole.TEACHER)
    course = Course(title=f"r17 {uuid.uuid4().hex[:6]}", description="synthetic", level=CourseLevel.BEGINNER, teacher_id=teacher.id)
    db.add(course)
    await db.flush()
    lesson = Lesson(course_id=course.id, title="r17 lesson", description="", order_index=1)
    db.add(lesson)
    await db.flush()
    deck = await _deck(db, lesson, pages)
    await db.commit()
    return teacher, course, lesson, deck


async def _deck(db, lesson, pages):
    deck = SlideDeck(lesson_id=lesson.id, original_file_path="/tmp/r17-synthetic.pdf", file_type=SlideFileType.PDF, status=SlideDeckStatus.READY)
    db.add(deck)
    await db.flush()
    for n in range(1, pages + 1):
        db.add(SlidePage(slide_deck_id=deck.id, page_number=n, title=f"p{n}", extracted_text=""))
    await db.flush()
    return deck


async def _enrolled_student(db, make_user, course):
    s = await make_user(UserRole.STUDENT)
    db.add(Enrollment(user_id=s.id, course_id=course.id, enrolled_at=datetime.now(UTC), progress_percent=0, completed_lessons_count=0))
    await db.commit()
    return s


def _stroke(page=1, **kw):
    base = {"id": uuid.uuid4(), "page_number": page, "kind": "pen", "color": "#ef4444", "size": 3,
            "points": [{"x": 0.1, "y": 0.1}, {"x": 0.2, "y": 0.25}], "text": None}
    base.update(kw)
    return base


# ------------------------------------------------------------------------------------------------------ annotations
async def test_owner_creates_lists_updates_and_soft_deletes(db, make_user):
    _, course, lesson, _ = await _lesson_with_deck(db, make_user)
    s = await _enrolled_student(db, make_user, course)
    p = _stroke(page=2)
    item, created = await annotation_service.create(db, lesson_id=lesson.id, user=s, payload=p)
    assert created and item["pageNumber"] == 2 and item["points"][1] == {"x": 0.2, "y": 0.25}
    again, created2 = await annotation_service.create(db, lesson_id=lesson.id, user=s, payload=p)   # retried save
    assert not created2 and again["id"] == item["id"]
    t, _ = await annotation_service.create(db, lesson_id=lesson.id, user=s, payload=_stroke(page=1, kind="text", text=" ghi chú ", points=[{"x": 0.5, "y": 0.5}]))
    assert t["text"] == "ghi chú"
    upd = await annotation_service.update_mine(db, annotation_id=uuid.UUID(t["id"]), user=s, payload={"text": "đã sửa"})
    assert upd["text"] == "đã sửa"
    listed = await annotation_service.list_mine(db, lesson_id=lesson.id, user=s)
    assert {i["id"] for i in listed["items"]} == {item["id"], t["id"]}
    await annotation_service.delete_mine(db, annotation_id=uuid.UUID(item["id"]), user=s)
    listed = await annotation_service.list_mine(db, lesson_id=lesson.id, user=s)
    assert [i["id"] for i in listed["items"]] == [t["id"]]
    row = await db.get(SlideAnnotation, uuid.UUID(item["id"]))
    await db.refresh(row)
    assert row.deleted_at is not None                     # soft delete: the row still exists


async def test_another_student_sees_and_touches_nothing(db, make_user):
    _, course, lesson, _ = await _lesson_with_deck(db, make_user)
    owner = await _enrolled_student(db, make_user, course)
    other = await _enrolled_student(db, make_user, course)
    item, _ = await annotation_service.create(db, lesson_id=lesson.id, user=owner, payload=_stroke())
    aid = uuid.UUID(item["id"])
    assert (await annotation_service.list_mine(db, lesson_id=lesson.id, user=other))["items"] == []
    for call in (
        lambda: annotation_service.update_mine(db, annotation_id=aid, user=other, payload={"color": "#000000"}),
        lambda: annotation_service.delete_mine(db, annotation_id=aid, user=other),
    ):
        with pytest.raises(HTTPException) as e:
            await call()
        assert e.value.status_code == 404
    with pytest.raises(HTTPException) as e:   # reusing someone else's id is a conflict, never an overwrite
        await annotation_service.create(db, lesson_id=lesson.id, user=other, payload=_stroke(id=aid))
    assert e.value.status_code == 409
    assert await annotation_service.clear_page(db, lesson_id=lesson.id, user=other, page_number=1) == 0
    row = await db.get(SlideAnnotation, aid)
    await db.refresh(row)
    assert row.deleted_at is None and row.color == "#ef4444" and row.user_id == owner.id


async def test_not_enrolled_and_teacher_are_refused(db, make_user):
    teacher, course, lesson, _ = await _lesson_with_deck(db, make_user)
    outsider = await make_user(UserRole.STUDENT)
    for user, code in ((outsider, 403), (teacher, 403), (await make_user(UserRole.ADMIN), 403)):
        with pytest.raises(HTTPException) as e:
            await annotation_service.create(db, lesson_id=lesson.id, user=user, payload=_stroke())
        assert e.value.status_code == code
        with pytest.raises(HTTPException) as e:
            await annotation_service.list_mine(db, lesson_id=lesson.id, user=user)
        assert e.value.status_code == code


async def test_unknown_page_and_unknown_lesson_are_404(db, make_user):
    _, course, lesson, _ = await _lesson_with_deck(db, make_user, pages=2)
    s = await _enrolled_student(db, make_user, course)
    with pytest.raises(HTTPException) as e:
        await annotation_service.create(db, lesson_id=lesson.id, user=s, payload=_stroke(page=3))
    assert e.value.status_code == 404
    with pytest.raises(HTTPException) as e:
        await annotation_service.list_mine(db, lesson_id=uuid.uuid4(), user=s)
    assert e.value.status_code == 404


async def test_clear_page_removes_only_that_page(db, make_user):
    _, course, lesson, _ = await _lesson_with_deck(db, make_user)
    s = await _enrolled_student(db, make_user, course)
    for page in (1, 1, 2):
        await annotation_service.create(db, lesson_id=lesson.id, user=s, payload=_stroke(page=page))
    assert await annotation_service.clear_page(db, lesson_id=lesson.id, user=s, page_number=1) == 2
    items = (await annotation_service.list_mine(db, lesson_id=lesson.id, user=s))["items"]
    assert [i["pageNumber"] for i in items] == [2]


async def test_per_page_cap(db, make_user):
    _, course, lesson, _ = await _lesson_with_deck(db, make_user)
    s = await _enrolled_student(db, make_user, course)
    with patch.object(annotation_service, "MAX_LIVE_PER_PAGE", 2):
        await annotation_service.create(db, lesson_id=lesson.id, user=s, payload=_stroke())
        await annotation_service.create(db, lesson_id=lesson.id, user=s, payload=_stroke())
        with pytest.raises(HTTPException) as e:
            await annotation_service.create(db, lesson_id=lesson.id, user=s, payload=_stroke())
        assert e.value.status_code == 409
        await annotation_service.create(db, lesson_id=lesson.id, user=s, payload=_stroke(page=2))   # other page unaffected


async def test_a_new_deck_hides_annotations_of_the_old_slides(db, make_user):
    _, course, lesson, _ = await _lesson_with_deck(db, make_user)
    s = await _enrolled_student(db, make_user, course)
    await annotation_service.create(db, lesson_id=lesson.id, user=s, payload=_stroke())
    await _deck(db, lesson, 2)
    await db.commit()
    assert (await annotation_service.list_mine(db, lesson_id=lesson.id, user=s))["items"] == []


@pytest.mark.parametrize("sql_values", [
    "'pen', '#zzzzzz', 3, '[{\"x\": 0, \"y\": 0}]', NULL",          # bad colour
    "'pen', '#000000', 0, '[{\"x\": 0, \"y\": 0}]', NULL",          # size out of range
    "'pen', '#000000', 3, '[]', NULL",                            # empty points
    "'pen', '#000000', 3, '{\"x\": 0}', NULL",                     # not an array
    "'text', '#000000', 3, '[{\"x\": 0, \"y\": 0}]', NULL",          # text kind without text
    "'text', '#000000', 3, '[{\"x\": 0, \"y\": 0}]', '   '",         # blank text
    "'text', '#000000', 3, '[{\"x\": 0, \"y\": 0},{\"x\": 1, \"y\": 1}]', 'a'",  # text with two anchors
    "'pen', '#000000', 3, '[{\"x\": 0, \"y\": 0}]', 'a'",           # stroke with text
    "'eraser', '#000000', 3, '[{\"x\": 0, \"y\": 0}]', NULL",       # unknown kind
])
async def test_database_constraints_reject_invalid_annotations(db, make_user, sql_values):
    _, course, lesson, deck = await _lesson_with_deck(db, make_user)
    s = await _enrolled_student(db, make_user, course)
    sid = s.id
    page_id = await db.scalar(select(SlidePage.id).where(SlidePage.slide_deck_id == deck.id, SlidePage.page_number == 1))
    with pytest.raises(IntegrityError):
        await db.execute(text(f"insert into slide_annotations (id, user_id, slide_page_id, kind, color, size, points, text) "
                              f"values ('{uuid.uuid4()}', '{sid}', '{page_id}', {sql_values})"))
    await db.rollback()


# ----------------------------------------------------------------------------------------------------- daily limit
async def test_limit_history_is_append_only_and_newest_wins(db, db_engine, make_user):
    admin = await make_user(UserRole.ADMIN)
    with patch("app.core.rate_limit.publish_effective_limit", AsyncMock()):
        with patch("app.services.ai_limit_service._usage_today", AsyncMock(return_value={"available": False, "day": "x"})), \
             patch("app.core.rate_limit.get_effective_daily_limit", AsyncMock(return_value=7)):
            await ai_limit_service.set_limit(db, admin=admin, daily_limit=7, reason="[R17-PG] first")
            cfg = await ai_limit_service.set_limit(db, admin=admin, daily_limit=9, reason="[R17-PG] second")
    assert cfg["effectiveLimit"] == 9 and cfg["source"] == "admin"
    assert [h["dailyLimit"] for h in cfg["history"][:2]] == [9, 7] and cfg["history"][0]["seq"] > cfg["history"][1]["seq"]
    # the resolver reads the real table (newest seq)
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    with patch("app.db.session.AsyncSessionLocal", factory):
        seq, limit = await rate_limit._load_effective_limit_from_db()
    assert limit == 9 and seq == cfg["history"][0]["seq"]
    newest = cfg["history"][0]["id"]
    for stmt in (f"update ai_daily_limit_settings set daily_limit = 1000 where id = '{newest}'",
                 f"delete from ai_daily_limit_settings where id = '{newest}'"):
        with pytest.raises(DBAPIError):
            await db.execute(text(stmt))
        await db.rollback()


async def test_returning_to_default_is_a_new_row(db, make_user):
    admin = await make_user(UserRole.ADMIN)
    with patch("app.core.rate_limit.publish_effective_limit", AsyncMock()), \
         patch("app.services.ai_limit_service._usage_today", AsyncMock(return_value={"available": False, "day": "x"})), \
         patch("app.core.rate_limit.get_effective_daily_limit", AsyncMock(return_value=50)):
        cfg = await ai_limit_service.set_limit(db, admin=admin, daily_limit=None, reason="[R17-PG] back to default")
    assert cfg["source"] == "environment" and cfg["effectiveLimit"] == get_settings().max_ai_requests_per_day_per_user
    assert cfg["history"][0]["dailyLimit"] is None


@pytest.mark.parametrize("limit, reason", [(0, "'valid reason'"), (1001, "'valid reason'"), (5, "'abc'"), (5, "'    abc   '")])
async def test_limit_constraints(db, make_user, limit, reason):
    admin = await make_user(UserRole.ADMIN)
    aid = admin.id
    with pytest.raises(IntegrityError):
        await db.execute(text(f"insert into ai_daily_limit_settings (id, daily_limit, changed_by, reason) values ('{uuid.uuid4()}', {limit}, '{aid}', {reason})"))
    await db.rollback()


# -------------------------------------------------------------------------------------------------- password reset
class _SessionRedis:
    def __init__(self) -> None:
        self.sets: dict[str, set] = {}
        self.kv: dict[str, str] = {}

    async def smembers(self, key):
        return set(self.sets.get(key, set()))

    async def delete(self, *keys):
        for k in keys:
            self.kv.pop(k, None)
            self.sets.pop(k, None)


@pytest.fixture
def outbox(tmp_path, monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "mail_transport", "local_outbox")
    monkeypatch.setattr(s, "mail_outbox_dir", str(tmp_path / "outbox"))
    return tmp_path / "outbox"


def _token_from_outbox(outbox, n=-1):
    files = sorted(outbox.glob("*.json"))
    msg = json.loads(files[n].read_text(encoding="utf-8"))
    return msg, msg["text"].split("token=")[1].split()[0]


async def _events(db, user_id):
    return [e.event for e in (await db.scalars(select(AuthSecurityEvent).where(AuthSecurityEvent.user_id == user_id).order_by(AuthSecurityEvent.created_at))).all()]


async def test_reset_happy_path_stores_only_the_hash_and_is_single_use(db, make_user, outbox):
    user = await make_user(UserRole.STUDENT)
    uid, email = user.id, user.email       # a rejected redemption rolls back, which expires ORM objects
    redis = _SessionRedis()
    redis.sets[f"user_refresh:{user.id}"] = {"jti-1"}
    redis.kv["refresh:jti-1"] = str(user.id)
    assert await auth_service.request_password_reset(db, email=user.email) is None
    msg, token = _token_from_outbox(outbox)
    assert msg["to"] == user.email and "đặt lại mật khẩu" in msg["subject"]
    rows = (await db.scalars(select(PasswordResetToken).where(PasswordResetToken.user_id == user.id))).all()
    assert len(rows) == 1 and rows[0].token_hash == hashlib.sha256(token.encode()).hexdigest() and token not in rows[0].token_hash
    assert timedelta(minutes=29) < rows[0].expires_at - rows[0].created_at <= timedelta(minutes=30, seconds=5)
    with patch("app.services.auth_service.get_redis", return_value=redis):
        await auth_service.reset_password(db, token=token, new_password="new-scratch-pass-1")
    await db.refresh(user)
    assert verify_password("new-scratch-pass-1", user.hashed_password)
    assert redis.kv == {} and redis.sets == {}                       # every session revoked
    with pytest.raises(HTTPException) as e:
        await auth_service.reset_password(db, token=token, new_password="another-pass-2")
    assert e.value.status_code == 400
    assert await _events(db, uid) == ["password_reset_requested", "password_reset_completed", "password_reset_rejected"]
    rejected = await db.scalar(select(AuthSecurityEvent).where(AuthSecurityEvent.user_id == uid, AuthSecurityEvent.event == "password_reset_rejected"))
    assert rejected.detail == "reason=used"
    # nothing identifying is in the audit
    dump = " ".join(str(e.detail) for e in (await db.scalars(select(AuthSecurityEvent).where(AuthSecurityEvent.user_id == uid))).all())
    assert email not in dump and token not in dump


async def test_unknown_email_creates_no_token_and_no_mail(db, outbox):
    before = await db.scalar(text("select count(*) from password_reset_tokens"))
    assert await auth_service.request_password_reset(db, email=f"nobody-{uuid.uuid4().hex[:6]}@example.com") is None
    assert await db.scalar(text("select count(*) from password_reset_tokens")) == before
    assert not outbox.exists() or not list(outbox.glob("*.json"))
    ev = await db.scalar(select(AuthSecurityEvent).where(AuthSecurityEvent.event == "password_reset_requested_unknown_account").order_by(AuthSecurityEvent.created_at.desc()))
    assert ev is not None and ev.user_id is None and ev.detail is None


async def test_a_new_request_invalidates_the_previous_link(db, make_user, outbox):
    user = await make_user(UserRole.STUDENT)
    uid = user.id
    await auth_service.request_password_reset(db, email=user.email)
    _, first = _token_from_outbox(outbox)
    await auth_service.request_password_reset(db, email=user.email)
    _, second = _token_from_outbox(outbox)
    assert first != second
    with pytest.raises(HTTPException):
        await auth_service.reset_password(db, token=first, new_password="new-scratch-pass-1")
    with patch("app.services.auth_service.get_redis", return_value=_SessionRedis()):
        await auth_service.reset_password(db, token=second, new_password="new-scratch-pass-1")
    assert "reason=invalidated" in [e.detail for e in (await db.scalars(select(AuthSecurityEvent).where(AuthSecurityEvent.user_id == uid))).all()]


async def test_expired_and_unknown_tokens_are_rejected(db, make_user):
    user = await make_user(UserRole.STUDENT)
    uid = user.id
    token = "expired-synthetic-token-" + uuid.uuid4().hex
    await db.execute(text("insert into password_reset_tokens (id, user_id, token_hash, created_at, expires_at) values (:i, :u, :h, now() - interval '1 hour', now() - interval '30 minutes')"),
                     {"i": uuid.uuid4(), "u": uid, "h": hashlib.sha256(token.encode()).hexdigest()})
    await db.commit()
    for t in (token, "never-issued-" + uuid.uuid4().hex, ""):
        with pytest.raises(HTTPException) as e:
            await auth_service.reset_password(db, token=t, new_password="new-scratch-pass-1")
        assert e.value.status_code == 400
    assert "reason=expired" in [e.detail for e in (await db.scalars(select(AuthSecurityEvent).where(AuthSecurityEvent.user_id == uid))).all()]


async def test_concurrent_double_redemption_succeeds_once(db, db_engine, make_user, outbox):
    user = await make_user(UserRole.STUDENT)
    await auth_service.request_password_reset(db, email=user.email)
    _, token = _token_from_outbox(outbox)
    factory = async_sessionmaker(db_engine, expire_on_commit=False)

    async def redeem(pw):
        async with factory() as s:
            try:
                await auth_service.reset_password(s, token=token, new_password=pw)
                return "ok"
            except HTTPException as e:
                return e.status_code

    with patch("app.services.auth_service.get_redis", return_value=_SessionRedis()):
        results = await asyncio.gather(redeem("concurrent-pass-A1"), redeem("concurrent-pass-B2"))
    assert sorted(map(str, results)) == ["400", "ok"]


async def test_reset_tables_constraints_and_audit_is_append_only(db, make_user):
    user = await make_user(UserRole.STUDENT)
    uid = user.id
    for h, exp in (("not-a-hash", "now() + interval '10 minutes'"), ("a" * 64, "now() - interval '1 minute'"), ("b" * 64, "now() + interval '3 hours'")):
        with pytest.raises(IntegrityError):
            await db.execute(text(f"insert into password_reset_tokens (id, user_id, token_hash, expires_at) values ('{uuid.uuid4()}', '{uid}', '{h}', {exp})"))
        await db.rollback()
    with pytest.raises(IntegrityError):
        await db.execute(text(f"insert into auth_security_events (id, user_id, event) values ('{uuid.uuid4()}', '{uid}', 'made_up_event')"))
    await db.rollback()
    eid = uuid.uuid4()
    await db.execute(text(f"insert into auth_security_events (id, user_id, event) values ('{eid}', '{uid}', 'password_reset_requested')"))
    await db.commit()
    for stmt in (f"update auth_security_events set detail = 'x' where id = '{eid}'", f"delete from auth_security_events where id = '{eid}'"):
        with pytest.raises(DBAPIError):
            await db.execute(text(stmt))
        await db.rollback()
