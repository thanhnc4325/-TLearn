"""Round 16 scratch-PostgreSQL tests (synthetic rows only; skipped unless TLEARN_SCRATCH_DB_TEST=1 on a scratch DB).

R16-D08  course AI-tutor question log: owner Teacher / Admin only, no student identity, answer + feedback paired, flagged filter.
R16-D03  AI Center health: a failing probe (alembic_version is not readable by tl_app) no longer aborts the request transaction.
"""
import uuid

import pytest
from fastapi import HTTPException

from app.models.chat import ChatMessage, ChatSession, MessageFeedback
from app.models.course import Course
from app.models.enums import ChatRole, CourseLevel, FeedbackRating, UserRole
from app.models.lesson import Lesson
from app.services import analytics_service


async def _course_with_chat(db, make_user):
    teacher = await make_user(UserRole.TEACHER)
    student = await make_user(UserRole.STUDENT)
    course = Course(title=f"r16 log {uuid.uuid4().hex[:6]}", description="synthetic", level=CourseLevel.BEGINNER, teacher_id=teacher.id)
    db.add(course)
    await db.flush()
    lesson = Lesson(course_id=course.id, title="r16 lesson", description="", order_index=1)
    db.add(lesson)
    await db.flush()
    s = ChatSession(user_id=student.id, lesson_id=lesson.id, title="t")
    db.add(s)
    await db.flush()
    q1 = ChatMessage(session_id=s.id, role=ChatRole.USER, content="What is the present simple?")
    db.add(q1)
    await db.flush()
    a1 = ChatMessage(session_id=s.id, role=ChatRole.ASSISTANT, content="It describes habits. [trang 2]", cited_pages=[2])
    db.add(a1)
    await db.commit()  # one exchange per request/transaction, as in production (created_at = transaction time)
    q2 = ChatMessage(session_id=s.id, role=ChatRole.USER, content="Is 'she go' correct?")
    db.add(q2)
    await db.flush()
    a2 = ChatMessage(session_id=s.id, role=ChatRole.ASSISTANT, content="Yes.")  # a wrong answer the student dislikes
    db.add(a2)
    await db.flush()
    db.add(MessageFeedback(message_id=a2.id, user_id=student.id, rating=FeedbackRating.DISLIKE, reported_flag=False))
    await db.commit()
    return teacher, student, course


async def test_owner_teacher_reads_the_question_log_without_student_identity(db, make_user):
    teacher, student, course = await _course_with_chat(db, make_user)
    out = await analytics_service.get_course_ai_questions(db, course_id=course.id, user=teacher)
    assert out["total"] == 2
    qs = {i["question"]: i for i in out["items"]}
    assert qs["Is 'she go' correct?"]["rating"] == "dislike" and qs["Is 'she go' correct?"]["answerExcerpt"] == "Yes."
    assert qs["What is the present simple?"]["rating"] is None and qs["What is the present simple?"]["citedPages"] == [2]
    flat = str(out)
    assert str(student.id) not in flat and student.email not in flat


async def test_flagged_filter_returns_only_disliked_or_reported_answers(db, make_user):
    teacher, _, course = await _course_with_chat(db, make_user)
    out = await analytics_service.get_course_ai_questions(db, course_id=course.id, user=teacher, only_flagged=True)
    assert out["total"] == 1 and out["items"][0]["question"] == "Is 'she go' correct?"


async def test_admin_may_read_and_other_roles_may_not(db, make_user):
    _, student, course = await _course_with_chat(db, make_user)
    admin = await make_user(UserRole.ADMIN)
    other_teacher = await make_user(UserRole.TEACHER)
    assert (await analytics_service.get_course_ai_questions(db, course_id=course.id, user=admin))["total"] == 2
    for u in (other_teacher, student):
        with pytest.raises(HTTPException) as e:
            await analytics_service.get_course_ai_questions(db, course_id=course.id, user=u)
        assert e.value.status_code == 403


async def test_ai_center_health_survives_an_unreadable_probe(db):
    from app.services.ai import ops_service

    out = await ops_service.health(db)
    # the request completes; the database part is OK whether or not the runtime role can read alembic_version
    assert out["database"]["ok"] is True
    assert "speaking_pipeline_7d" in out
    if out["database"]["revision"] is None:
        assert out["database"]["in_sync"] is None and "least privilege" in out["database"]["revision_note"]
