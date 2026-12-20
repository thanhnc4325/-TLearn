"""READ-ONLY: the re-score relationship queries against the isolated scratch schema (k2). Skipped unless TLEARN_SCRATCH_DB_TEST=1. SELECTs only."""
import os

import pytest
from sqlalchemy import text

from app.db.session import AsyncSessionLocal, engine as app_engine
from app.services.speaking.execution_adapters import SqlRelationships

pytestmark = pytest.mark.skipif(os.environ.get("TLEARN_SCRATCH_DB_TEST") != "1", reason="scratch-DB test")


@pytest.fixture(autouse=True)
async def _fresh_pool_per_test():
    """ROOT CAUSE of the "Future attached to a different loop" failure seen only in whole-directory runs: this test uses the MODULE-LEVEL engine (AsyncSessionLocal) and pytest-asyncio gives every test its own event loop,
    so a connection pooled by an earlier test (which ran on another loop) was handed to this one. The sibling day5m task-body tests already dispose the pool around each test; this file now does the same."""
    await app_engine.dispose()
    yield
    await app_engine.dispose()


@pytest.mark.asyncio
async def test_relationship_queries_match_the_data_for_a_real_course_and_reject_other_teachers():
    async with AsyncSessionLocal() as db:
        rel = SqlRelationships(db)
        row = (await db.execute(text(
            "select c.teacher_id::text, l.id::text, e.user_id::text from courses c join lessons l on l.course_id = c.id "
            "join enrollments e on e.course_id = c.id limit 1"))).first()
        if row is None:
            pytest.skip("scratch database has no course with a lesson and an enrolment")
        teacher, lesson, student = row
        other = (await db.execute(text("select id::text from users where role::text = 'teacher' and id::text <> :t limit 1"), {"t": teacher})).scalar()
        assert await rel.teacher_owns_course_of_lesson(teacher, lesson) is True
        assert await rel.student_enrolled_in_course_of_lesson(student, lesson) is True
        stranger = (await db.execute(text("select gen_random_uuid()::text"))).scalar()
        assert await rel.student_enrolled_in_course_of_lesson(stranger, lesson) is False
        # O-13 scope: the student is enrolled in a course of THIS teacher, and not of a teacher with no such enrolment
        assert await rel.student_enrolled_in_teachers_course(student, teacher) is True
        assert await rel.student_enrolled_in_teachers_course(stranger, teacher) is False
        if other:
            assert await rel.teacher_owns_course_of_lesson(other, lesson) is False
            linked = (await db.execute(text("select 1 from enrollments e join courses c on c.id = e.course_id where e.user_id::text = :s and c.teacher_id::text = :o limit 1"),
                                       {"s": student, "o": other})).first() is not None
            assert await rel.student_enrolled_in_teachers_course(student, other) is linked
        await db.rollback()
