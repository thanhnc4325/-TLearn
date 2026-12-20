"""Unit tests for analytics_service — pure rule functions are tested with
plain Python inputs (no mocking needed); the async orchestrator is tested
with a mocked AsyncSession. No Gemini/AI call exists anywhere in this
module, matching the Step 2 rule-based-only decision.

Note on ownership/permission: GET /analytics/me takes no user_id parameter
at all — it always computes for the JWT-authenticated caller, so there is
no cross-user lookup path to test at the service layer (the router's
require_role(STUDENT) is the only gate, already covered by the same
pattern tested elsewhere for other routers)."""

import uuid
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

from app.models.assignment import Assignment, GradingResult, Submission
from app.models.course import Course, Enrollment
from app.models.enums import AssignmentType, CourseLevel, UserRole
from app.models.lesson import Lesson
from app.models.user import User
from app.schemas.analytics import MistakeFrequencyOut
from app.services import analytics_service
from app.services.analytics_service import (
    LEVEL_BENCHMARKS,
    GradedSubmissionFact,
    RecommendationInputs,
    build_recommendations,
    compute_overall_score,
    compute_skill_breakdown,
    compute_weaknesses,
)


def _fact(**overrides) -> GradedSubmissionFact:
    defaults = dict(
        assignment_id=uuid.uuid4(),
        assignment_title="Essay 1",
        assignment_type=AssignmentType.WRITING,
        percentage=80.0,
        course_level=CourseLevel.INTERMEDIATE,
        graded_at=datetime.now(UTC),
        error_annotations=[],
    )
    defaults.update(overrides)
    return GradedSubmissionFact(**defaults)


# --- compute_overall_score: deterministic, no fake data on empty input -----------------


def test_compute_overall_score_empty_returns_zero_not_fake_value() -> None:
    assert compute_overall_score([]) == 0.0


def test_compute_overall_score_averages_percentages() -> None:
    assert compute_overall_score([80.0, 60.0, 100.0]) == 80.0


# --- compute_skill_breakdown: only skills with real data appear -----------------------


def test_skill_breakdown_omits_skills_with_no_graded_submissions() -> None:
    facts = [_fact(assignment_type=AssignmentType.WRITING, percentage=90.0)]

    result = compute_skill_breakdown(facts)

    skills = {s.skill for s in result}
    assert skills == {"Writing"}  # no Speaking/Listening/Reading fabricated


def test_skill_breakdown_computes_writing_and_speaking_independently() -> None:
    facts = [
        _fact(assignment_type=AssignmentType.WRITING, percentage=90.0),
        _fact(assignment_type=AssignmentType.WRITING, percentage=70.0),
        _fact(assignment_type=AssignmentType.SPEAKING, percentage=60.0),
    ]

    result = {s.skill: s for s in compute_skill_breakdown(facts)}

    assert result["Writing"].score == 80.0
    assert result["Speaking"].score == 60.0


def test_skill_breakdown_benchmark_uses_most_recent_submissions_course_level() -> None:
    older = _fact(
        assignment_type=AssignmentType.WRITING,
        course_level=CourseLevel.BEGINNER,
        graded_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    newer = _fact(
        assignment_type=AssignmentType.WRITING,
        course_level=CourseLevel.ADVANCED,
        graded_at=datetime(2026, 6, 1, tzinfo=UTC),
    )

    [result] = compute_skill_breakdown([older, newer])

    assert result.benchmark == LEVEL_BENCHMARKS[CourseLevel.ADVANCED]


def test_skill_breakdown_returns_empty_list_when_no_facts() -> None:
    assert compute_skill_breakdown([]) == []


# --- compute_weaknesses: real repeated-mistake counting, deterministic ----------------


def test_compute_weaknesses_counts_repeated_mistakes() -> None:
    facts = [
        _fact(
            error_annotations=[
                {
                    "original_text": "go",
                    "corrected_text": "went",
                    "error_type": "grammar",
                    "explanation": "past tense",
                }
            ],
            graded_at=datetime(2026, 1, 1, tzinfo=UTC),
        ),
        _fact(
            error_annotations=[
                {
                    "original_text": "Go",
                    "corrected_text": "went",
                    "error_type": "grammar",
                    "explanation": "past tense again",
                }
            ],
            graded_at=datetime(2026, 6, 1, tzinfo=UTC),
        ),
    ]

    [result] = compute_weaknesses(facts, category="grammar")

    assert result.topic == "Go"  # normalized match ("go" == "Go"), most recent casing kept
    assert result.error_count == 2
    assert result.suggestion == "past tense again"  # from the more recent occurrence


def test_compute_weaknesses_filters_by_category() -> None:
    facts = [
        _fact(
            error_annotations=[
                {
                    "original_text": "a",
                    "corrected_text": "b",
                    "error_type": "grammar",
                    "explanation": "",
                },
                {
                    "original_text": "c",
                    "corrected_text": "d",
                    "error_type": "vocabulary",
                    "explanation": "",
                },
            ]
        )
    ]

    grammar = compute_weaknesses(facts, category="grammar")
    vocab = compute_weaknesses(facts, category="vocabulary")

    assert len(grammar) == 1 and grammar[0].topic == "a"
    assert len(vocab) == 1 and vocab[0].topic == "c"


def test_compute_weaknesses_returns_empty_when_no_errors() -> None:
    assert compute_weaknesses([_fact(error_annotations=[])], category="grammar") == []


def test_compute_weaknesses_caps_at_five_topics() -> None:
    facts = [
        _fact(
            error_annotations=[
                {
                    "original_text": f"word{i}",
                    "corrected_text": "x",
                    "error_type": "grammar",
                    "explanation": "",
                }
            ]
        )
        for i in range(8)
    ]

    result = compute_weaknesses(facts, category="grammar")

    assert len(result) == 5


# --- build_recommendations: deterministic rules, priority ordering, capped -------------


def test_build_recommendations_empty_inputs_yields_empty_list() -> None:
    assert build_recommendations(RecommendationInputs()) == []


def test_build_recommendations_low_progress_course_is_high_priority() -> None:
    course_id = uuid.uuid4()
    inputs = RecommendationInputs(low_progress_courses=[(course_id, "Business English", 20.0)])

    [rec] = build_recommendations(inputs)

    assert rec.priority == "high"
    assert rec.type == "lesson"
    assert f"/courses/{course_id}" == rec.link_url


def test_build_recommendations_low_score_assignment_is_high_priority_review() -> None:
    assignment_id = uuid.uuid4()
    inputs = RecommendationInputs(low_score_assignments=[(assignment_id, "Essay 1", 40.0)])

    [rec] = build_recommendations(inputs)

    assert rec.priority == "high"
    assert rec.type == "review"


def test_build_recommendations_incomplete_lesson_links_to_lesson_viewer_route() -> None:
    lesson_id, course_id = uuid.uuid4(), uuid.uuid4()
    inputs = RecommendationInputs(incomplete_lessons=[(lesson_id, course_id, "Day 06")])

    [rec] = build_recommendations(inputs)

    assert rec.link_url == f"/courses/{course_id}/learn/{lesson_id}"
    assert rec.priority == "medium"


def test_build_recommendations_unattempted_assignment_is_practice_type() -> None:
    assignment_id = uuid.uuid4()
    inputs = RecommendationInputs(unattempted_assignments=[(assignment_id, "Quiz 1")])

    [rec] = build_recommendations(inputs)

    assert rec.type == "practice"
    assert rec.priority == "medium"


def test_build_recommendations_ignores_weak_topic_below_threshold() -> None:
    weak = MistakeFrequencyOut(
        id="grammar-0",
        category="grammar",
        topic="go",
        errorCount=1,  # below WEAK_TOPIC_MIN_COUNT
        lastEncountered=datetime.now(UTC).isoformat(),
        example="go",
        suggestion="use went",
    )
    inputs = RecommendationInputs(weak_topics=[weak])

    assert build_recommendations(inputs) == []


def test_build_recommendations_includes_weak_topic_at_threshold() -> None:
    weak = MistakeFrequencyOut(
        id="grammar-0",
        category="grammar",
        topic="go",
        errorCount=2,
        lastEncountered=datetime.now(UTC).isoformat(),
        example="go",
        suggestion="use went",
    )
    inputs = RecommendationInputs(weak_topics=[weak])

    [rec] = build_recommendations(inputs)

    assert rec.type == "practice"
    assert rec.priority == "low"


def test_build_recommendations_sorted_by_priority_high_first() -> None:
    inputs = RecommendationInputs(
        unattempted_assignments=[(uuid.uuid4(), "Quiz 1")],  # medium
        low_progress_courses=[(uuid.uuid4(), "Course A", 10.0)],  # high
    )

    result = build_recommendations(inputs)

    assert result[0].priority == "high"
    assert result[1].priority == "medium"


def test_build_recommendations_caps_total_count() -> None:
    inputs = RecommendationInputs(
        low_progress_courses=[(uuid.uuid4(), f"Course {i}", 10.0) for i in range(10)]
    )

    result = build_recommendations(inputs)

    assert len(result) <= 5


# --- get_student_analytics: async orchestrator, mocked AsyncSession -------------------


def _make_student() -> User:
    return User(
        id=uuid.uuid4(),
        email="s@example.com",
        hashed_password="x",
        full_name="S",
        role=UserRole.STUDENT,
    )


def _mock_db_for_orchestrator(
    *, enrollments: list = None, results_by_keyword: dict[str, list] = None
):
    """Dispatches db.execute() results by matching keywords against the
    compiled statement text — robust to the orchestrator's data-dependent
    call ordering (e.g. the assignments query only runs when a course has
    any lessons with assignments)."""
    db = MagicMock()
    enrollments = enrollments or []
    results_by_keyword = results_by_keyword or {}

    async def _execute(stmt):
        text = str(stmt)
        result = MagicMock()
        if "enrollments" in text and "courses" in text:
            result.all.return_value = enrollments
            return result
        for keyword, rows in results_by_keyword.items():
            if keyword in text:
                result.scalars.return_value.all.return_value = rows
                result.all.return_value = rows
                return result
        result.scalars.return_value.all.return_value = []
        result.all.return_value = []
        return result

    db.execute = AsyncMock(side_effect=_execute)
    db.scalar = AsyncMock(return_value=0)
    return db


async def test_get_student_analytics_with_no_data_is_honest_not_fake() -> None:
    """A brand-new student with zero enrollments/submissions/chat activity
    must get real zeros/empty-lists back, never a fabricated-looking
    positive number."""
    student = _make_student()
    db = _mock_db_for_orchestrator(enrollments=[])

    result = await analytics_service.get_student_analytics(db, user=student)

    assert result.overall_score == 0.0
    assert result.total_study_hours == 0.0
    assert result.completed_lessons_count == 0
    assert result.total_questions_asked_to_ai == 0
    assert result.skill_breakdown == []
    assert result.weekly_hours == []
    assert result.grammar_weaknesses == []
    assert result.vocabulary_weaknesses == []
    assert result.recommendations == []


async def test_get_student_analytics_reports_low_progress_course_recommendation() -> None:
    student = _make_student()
    teacher_id = uuid.uuid4()
    course = Course(
        id=uuid.uuid4(),
        title="Business English",
        description="",
        level=CourseLevel.BEGINNER,
        teacher_id=teacher_id,
    )
    enrollment = Enrollment(
        id=uuid.uuid4(),
        user_id=student.id,
        course_id=course.id,
        enrolled_at=datetime.now(UTC),
        progress_percent=10.0,
        completed_lessons_count=0,
    )
    db = _mock_db_for_orchestrator(enrollments=[(enrollment, course)])

    result = await analytics_service.get_student_analytics(db, user=student)

    assert any(r.priority == "high" and course.title in r.title for r in result.recommendations)


# --- get_course_analytics: Teacher/Admin class-level view -------------------------------


def _mock_course_analytics_db(
    *,
    course,
    enrollments: list = None,
    lessons: list = None,
    completed_count: int = 0,
    questions_count: int = 0,
    graded_rows: list = None,
) -> MagicMock:
    db = MagicMock()
    db.get = AsyncMock(return_value=course)
    db.scalar = AsyncMock(side_effect=[completed_count, questions_count])

    async def _execute(stmt):
        text = str(stmt)
        result = MagicMock()
        if "enrollments" in text:
            result.scalars.return_value.all.return_value = enrollments or []
        elif "lessons" in text:
            result.scalars.return_value.all.return_value = lessons or []
        elif "grading_results" in text:
            result.all.return_value = graded_rows or []
        else:
            result.scalars.return_value.all.return_value = []
            result.all.return_value = []
        return result

    db.execute = AsyncMock(side_effect=_execute)
    return db


def _teacher_course(**overrides) -> Course:
    defaults = dict(
        id=uuid.uuid4(), title="C", description="", level=CourseLevel.BEGINNER,
        teacher_id=uuid.uuid4(),
    )
    defaults.update(overrides)
    return Course(**defaults)


async def test_get_course_analytics_allows_owning_teacher_with_no_data_is_honest() -> None:
    teacher_id = uuid.uuid4()
    course = _teacher_course(teacher_id=teacher_id)
    teacher = User(
        id=teacher_id, email="t@example.com", hashed_password="x", full_name="T",
        role=UserRole.TEACHER,
    )
    db = _mock_course_analytics_db(course=course, enrollments=[])

    result = await analytics_service.get_course_analytics(db, course_id=course.id, user=teacher)

    assert result.total_students == 0
    assert result.average_progress_percent == 0.0
    assert result.completed_lessons_total == 0
    assert result.overall_score == 0.0
    assert result.skill_breakdown == []
    assert result.grammar_weaknesses == []


async def test_get_course_analytics_rejects_non_owning_teacher() -> None:
    from fastapi import HTTPException

    import pytest as _pytest

    owner_id = uuid.uuid4()
    course = _teacher_course(teacher_id=owner_id)
    other_teacher = User(
        id=uuid.uuid4(), email="o@example.com", hashed_password="x", full_name="O",
        role=UserRole.TEACHER,
    )
    db = _mock_course_analytics_db(course=course, enrollments=[])

    with _pytest.raises(HTTPException) as exc_info:
        await analytics_service.get_course_analytics(db, course_id=course.id, user=other_teacher)

    assert exc_info.value.status_code == 403


async def test_get_course_analytics_allows_admin_for_any_course() -> None:
    course = _teacher_course(teacher_id=uuid.uuid4())
    admin = User(
        id=uuid.uuid4(), email="admin@example.com", hashed_password="x", full_name="A",
        role=UserRole.ADMIN,
    )
    db = _mock_course_analytics_db(course=course, enrollments=[])

    result = await analytics_service.get_course_analytics(db, course_id=course.id, user=admin)

    assert result.total_students == 0


async def test_get_course_analytics_averages_progress_across_enrollments() -> None:
    teacher_id = uuid.uuid4()
    course = _teacher_course(teacher_id=teacher_id)
    teacher = User(
        id=teacher_id, email="t@example.com", hashed_password="x", full_name="T",
        role=UserRole.TEACHER,
    )
    enrollments = [
        Enrollment(
            id=uuid.uuid4(), user_id=uuid.uuid4(), course_id=course.id,
            enrolled_at=datetime.now(UTC), progress_percent=p, completed_lessons_count=0,
        )
        for p in (20.0, 60.0, 100.0)
    ]
    db = _mock_course_analytics_db(course=course, enrollments=enrollments)

    result = await analytics_service.get_course_analytics(db, course_id=course.id, user=teacher)

    assert result.total_students == 3
    assert result.average_progress_percent == 60.0


async def test_get_course_analytics_aggregates_skill_scores_across_all_students() -> None:
    """Confirms facts from MULTIPLE different students' graded submissions
    are pooled into one class-wide skill_breakdown/weaknesses, not scoped
    to a single student the way get_student_analytics is."""
    teacher_id = uuid.uuid4()
    course = _teacher_course(teacher_id=teacher_id, level=CourseLevel.INTERMEDIATE)
    teacher = User(
        id=teacher_id, email="t@example.com", hashed_password="x", full_name="T",
        role=UserRole.TEACHER,
    )
    lesson = Lesson(
        id=uuid.uuid4(), course_id=course.id, title="L1", order_index=0, description="",
        duration_minutes=0,
    )
    assignment = Assignment(
        id=uuid.uuid4(), lesson_id=lesson.id, type=AssignmentType.WRITING, title="Essay",
        instructions="", max_score=100,
    )
    student_a_submission = Submission(
        id=uuid.uuid4(), assignment_id=assignment.id, user_id=uuid.uuid4(),
        type=AssignmentType.WRITING, submitted_at=datetime.now(UTC),
    )
    student_b_submission = Submission(
        id=uuid.uuid4(), assignment_id=assignment.id, user_id=uuid.uuid4(),
        type=AssignmentType.WRITING, submitted_at=datetime.now(UTC),
    )
    result_a = GradingResult(
        id=uuid.uuid4(), submission_id=student_a_submission.id, overall_score=90, max_score=100,
        summary_feedback="", graded_at=datetime.now(UTC),
    )
    result_b = GradingResult(
        id=uuid.uuid4(), submission_id=student_b_submission.id, overall_score=50, max_score=100,
        summary_feedback="", graded_at=datetime.now(UTC),
    )
    db = _mock_course_analytics_db(
        course=course,
        enrollments=[],
        lessons=[lesson],
        graded_rows=[
            (result_a, student_a_submission, assignment),
            (result_b, student_b_submission, assignment),
        ],
    )

    result = await analytics_service.get_course_analytics(db, course_id=course.id, user=teacher)

    assert result.overall_score == 70.0  # (90 + 50) / 2, pooled across both students
    assert len(result.skill_breakdown) == 1
    assert result.skill_breakdown[0].skill == "Writing"
