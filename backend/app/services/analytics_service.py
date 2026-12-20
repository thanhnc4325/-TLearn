"""Student learning analytics — rule-based only (no AI/Gemini call, per the
approved Step 2 decision). Split into pure, deterministic functions (easy to
unit test with plain inputs) plus a thin async orchestrator that fetches
rows and calls them.

Honesty note on fields with no real data source in the current schema:
`total_study_hours` and `weekly_hours` require a study-session/activity-
duration tracker that does not exist anywhere in this backend (no
login/session-time table). Rather than fabricate a plausible-looking
number, these are returned as 0.0 / [] — genuinely "no data yet", not a
guess. A future feature would need a dedicated tracking table for these.
"""

import uuid
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from fastapi import HTTPException, status

from app.models.analytics import Progress
from app.models.assignment import Assignment, GradingResult, Submission
from app.models.chat import ChatMessage, ChatSession
from app.models.course import Course, Enrollment
from app.models.enums import AssignmentType, ChatRole, CourseLevel, ProgressStatus, UserRole
from app.models.lesson import Lesson
from app.models.user import User
from app.schemas.analytics import (
    CourseAnalyticsOut,
    LearningRecommendationOut,
    MistakeFrequencyOut,
    SkillScoreOut,
    StudentAnalyticsOut,
)

# A fixed, disclosed target threshold per course level — a declared business
# rule (not a fabricated per-student observation, and not a cohort average
# we have no data source for).
LEVEL_BENCHMARKS: dict[CourseLevel, float] = {
    CourseLevel.BEGINNER: 60.0,
    CourseLevel.INTERMEDIATE: 70.0,
    CourseLevel.ADVANCED: 80.0,
}

LOW_PROGRESS_THRESHOLD = 50.0
LOW_SCORE_THRESHOLD = 60.0
WEAK_TOPIC_MIN_COUNT = 2
MAX_RECOMMENDATIONS = 5

_PRIORITY_ORDER = {"high": 0, "medium": 1, "low": 2}


@dataclass
class GradedSubmissionFact:
    assignment_id: uuid.UUID
    assignment_title: str
    assignment_type: AssignmentType
    percentage: float
    course_level: CourseLevel
    graded_at: datetime
    error_annotations: list[dict]


@dataclass
class RecommendationInputs:
    low_progress_courses: list[tuple[uuid.UUID, str, float]] = field(default_factory=list)
    incomplete_lessons: list[tuple[uuid.UUID, uuid.UUID, str]] = field(default_factory=list)
    unattempted_assignments: list[tuple[uuid.UUID, str]] = field(default_factory=list)
    low_score_assignments: list[tuple[uuid.UUID, str, float]] = field(default_factory=list)
    weak_topics: list[MistakeFrequencyOut] = field(default_factory=list)


# --- pure, deterministic rule functions ------------------------------------------------


def compute_overall_score(percentages: list[float]) -> float:
    if not percentages:
        return 0.0
    return round(sum(percentages) / len(percentages), 2)


def compute_skill_breakdown(facts: list[GradedSubmissionFact]) -> list[SkillScoreOut]:
    """Only Writing/Speaking have a real graded-score data source today (no
    Listening/Reading assignment type exists in the schema) — skills with no
    graded submissions are omitted entirely, never given a fake score."""
    skill_names: dict[AssignmentType, str] = {
        AssignmentType.WRITING: "Writing",
        AssignmentType.SPEAKING: "Speaking",
    }
    result: list[SkillScoreOut] = []
    for assignment_type, skill_name in skill_names.items():
        relevant = [f for f in facts if f.assignment_type == assignment_type]
        if not relevant:
            continue
        score = compute_overall_score([f.percentage for f in relevant])
        most_recent = max(relevant, key=lambda f: f.graded_at)
        benchmark = LEVEL_BENCHMARKS[most_recent.course_level]
        result.append(SkillScoreOut(skill=skill_name, score=score, benchmark=benchmark))
    return result


def compute_weaknesses(
    facts: list[GradedSubmissionFact], *, category: str
) -> list[MistakeFrequencyOut]:
    """Groups real error_annotations (from Gemini writing grading, Step 1) by
    normalized original_text — counts genuinely repeated specific mistakes,
    no clustering/AI involved."""
    buckets: dict[str, dict] = {}
    for f in facts:
        for ann in f.error_annotations or []:
            if ann.get("error_type") != category:
                continue
            topic = (ann.get("original_text") or "").strip()
            if not topic:
                continue
            key = topic.lower()
            bucket = buckets.setdefault(
                key,
                {
                    "topic": topic,
                    "count": 0,
                    "example": topic,
                    "suggestion": ann.get("explanation", ""),
                    "last": f.graded_at,
                },
            )
            bucket["count"] += 1
            if f.graded_at >= bucket["last"]:
                bucket["last"] = f.graded_at
                bucket["topic"] = topic
                bucket["suggestion"] = ann.get("explanation", "")
                bucket["example"] = topic

    ordered = sorted(buckets.values(), key=lambda b: (-b["count"], b["topic"]))[:5]
    return [
        MistakeFrequencyOut(
            id=f"{category}-{i}",
            category=category,
            topic=b["topic"],
            errorCount=b["count"],
            lastEncountered=b["last"].isoformat(),
            example=b["example"],
            suggestion=b["suggestion"],
        )
        for i, b in enumerate(ordered)
    ]


def build_recommendations(inputs: RecommendationInputs) -> list[LearningRecommendationOut]:
    recs: list[LearningRecommendationOut] = []

    for course_id, title, percent in inputs.low_progress_courses:
        recs.append(
            LearningRecommendationOut(
                id=f"course-{course_id}",
                title=f"Tiếp tục khóa học {title}",
                type="lesson",
                reason=f"Tiến độ hiện tại của bạn chỉ {percent:.0f}%.",
                linkUrl=f"/courses/{course_id}",
                priority="high",
            )
        )

    for assignment_id, title, percent in inputs.low_score_assignments:
        recs.append(
            LearningRecommendationOut(
                id=f"review-{assignment_id}",
                title=f"Ôn lại bài tập {title}",
                type="review",
                reason=f"Điểm gần nhất của bạn chỉ {percent:.0f}%.",
                linkUrl=f"/assignments/{assignment_id}",
                priority="high",
            )
        )

    for lesson_id, course_id, title in inputs.incomplete_lessons:
        recs.append(
            LearningRecommendationOut(
                id=f"lesson-{lesson_id}",
                title=f"Hoàn thành bài học {title}",
                type="lesson",
                reason="Bạn chưa hoàn thành bài học này.",
                linkUrl=f"/courses/{course_id}/learn/{lesson_id}",
                priority="medium",
            )
        )

    for assignment_id, title in inputs.unattempted_assignments:
        recs.append(
            LearningRecommendationOut(
                id=f"assignment-{assignment_id}",
                title=f"Làm bài tập {title}",
                type="practice",
                reason="Bạn chưa nộp bài tập này.",
                linkUrl=f"/assignments/{assignment_id}",
                priority="medium",
            )
        )

    for weak in inputs.weak_topics:
        if weak.error_count >= WEAK_TOPIC_MIN_COUNT:
            recs.append(
                LearningRecommendationOut(
                    id=f"topic-{weak.id}",
                    title=f"Luyện tập lại: {weak.topic}",
                    type="practice",
                    reason=f"Bạn đã gặp lỗi này {weak.error_count} lần.",
                    linkUrl="/assignments",
                    priority="low",
                )
            )

    recs.sort(key=lambda r: _PRIORITY_ORDER[r.priority])
    return recs[:MAX_RECOMMENDATIONS]


# --- async orchestrator: fetch real rows, call the pure functions above ----------------


async def get_student_analytics(db: AsyncSession, *, user: User) -> StudentAnalyticsOut:
    enrollments_result = await db.execute(
        select(Enrollment, Course).join(Course, Enrollment.course_id == Course.id).where(
            Enrollment.user_id == user.id
        )
    )
    enrollments = enrollments_result.all()

    completed_lessons_count = 0
    incomplete_lessons: list[tuple[uuid.UUID, uuid.UUID, str]] = []
    unattempted_assignments: list[tuple[uuid.UUID, str]] = []
    low_progress_courses: list[tuple[uuid.UUID, str, float]] = []

    for enrollment, course in enrollments:
        if enrollment.progress_percent < LOW_PROGRESS_THRESHOLD:
            low_progress_courses.append((course.id, course.title, enrollment.progress_percent))

        lessons_result = await db.execute(
            select(Lesson).where(Lesson.course_id == course.id).order_by(Lesson.order_index)
        )
        lessons = lessons_result.scalars().all()
        lesson_ids = [lesson.id for lesson in lessons]

        progress_result = await db.execute(
            select(Progress).where(Progress.user_id == user.id, Progress.lesson_id.in_(lesson_ids))
        )
        progress_by_lesson = {p.lesson_id: p.status for p in progress_result.scalars().all()}

        for lesson in lessons:
            status = progress_by_lesson.get(lesson.id, ProgressStatus.NOT_STARTED)
            if status == ProgressStatus.COMPLETED:
                completed_lessons_count += 1
            elif not incomplete_lessons:  # keep only the first, most relevant one per pass
                incomplete_lessons.append((lesson.id, course.id, lesson.title))

        assignments_result = await db.execute(
            select(Assignment).where(Assignment.lesson_id.in_(lesson_ids))
        )
        assignments = assignments_result.scalars().all()
        if assignments:
            submitted_result = await db.execute(
                select(Submission.assignment_id).where(
                    Submission.user_id == user.id,
                    Submission.assignment_id.in_([a.id for a in assignments]),
                )
            )
            submitted_ids = {row[0] for row in submitted_result.all()}
            for assignment in assignments:
                if assignment.id not in submitted_ids:
                    unattempted_assignments.append((assignment.id, assignment.title))

    total_questions_count = await db.scalar(
        select(func.count())
        .select_from(ChatMessage)
        .join(ChatSession, ChatMessage.session_id == ChatSession.id)
        .where(ChatSession.user_id == user.id, ChatMessage.role == ChatRole.USER)
    ) or 0

    graded_result = await db.execute(
        select(GradingResult, Submission, Assignment, Course)
        .join(Submission, GradingResult.submission_id == Submission.id)
        .join(Assignment, Submission.assignment_id == Assignment.id)
        .join(Lesson, Assignment.lesson_id == Lesson.id)
        .join(Course, Lesson.course_id == Course.id)
        .where(Submission.user_id == user.id)
    )
    facts: list[GradedSubmissionFact] = []
    low_score_assignments: list[tuple[uuid.UUID, str, float]] = []
    for result, submission, assignment, course in graded_result.all():
        percentage = (result.overall_score / result.max_score * 100) if result.max_score else 0.0
        facts.append(
            GradedSubmissionFact(
                assignment_id=assignment.id,
                assignment_title=assignment.title,
                assignment_type=submission.type,
                percentage=percentage,
                course_level=course.level,
                graded_at=result.graded_at,
                error_annotations=result.error_annotations or [],
            )
        )
        if percentage < LOW_SCORE_THRESHOLD:
            low_score_assignments.append((assignment.id, assignment.title, percentage))

    overall_score = compute_overall_score([f.percentage for f in facts])
    skill_breakdown = compute_skill_breakdown(facts)
    grammar_weaknesses = compute_weaknesses(facts, category="grammar")
    vocabulary_weaknesses = compute_weaknesses(facts, category="vocabulary")

    recommendations = build_recommendations(
        RecommendationInputs(
            low_progress_courses=low_progress_courses,
            incomplete_lessons=incomplete_lessons,
            unattempted_assignments=unattempted_assignments,
            low_score_assignments=low_score_assignments,
            weak_topics=[*grammar_weaknesses, *vocabulary_weaknesses],
        )
    )

    return StudentAnalyticsOut(
        userId=str(user.id),
        overallScore=overall_score,
        totalStudyHours=0.0,  # no activity-duration tracking exists yet — see module docstring
        completedLessonsCount=completed_lessons_count,
        totalQuestionsAskedToAi=total_questions_count,
        skillBreakdown=skill_breakdown,
        weeklyHours=[],  # no activity-duration tracking exists yet — see module docstring
        grammarWeaknesses=grammar_weaknesses,
        vocabularyWeaknesses=vocabulary_weaknesses,
        recommendations=recommendations,
    )


def _assert_can_manage_course_analytics(course: Course, user: User) -> None:
    if user.role != UserRole.ADMIN and course.teacher_id != user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Bạn không có quyền xem phân tích của khóa học này.",
        )


async def get_course_analytics(
    db: AsyncSession, *, course_id: uuid.UUID, user: User
) -> CourseAnalyticsOut:
    """Teacher/Admin class-level view — same real-data-only rules as
    get_student_analytics, aggregated across every student enrolled in this
    course rather than one student's own courses."""
    course = await db.get(Course, course_id)
    if course is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy khóa học."
        )
    _assert_can_manage_course_analytics(course, user)

    enrollments_result = await db.execute(
        select(Enrollment).where(Enrollment.course_id == course_id)
    )
    enrollments = enrollments_result.scalars().all()
    total_students = len(enrollments)
    average_progress_percent = (
        round(sum(e.progress_percent for e in enrollments) / total_students, 2)
        if total_students
        else 0.0
    )

    lessons_result = await db.execute(
        select(Lesson).where(Lesson.course_id == course_id)
    )
    lessons = lessons_result.scalars().all()
    lesson_ids = [lesson.id for lesson in lessons]

    completed_lessons_total = 0
    if lesson_ids:
        completed_lessons_total = await db.scalar(
            select(func.count())
            .select_from(Progress)
            .where(
                Progress.lesson_id.in_(lesson_ids), Progress.status == ProgressStatus.COMPLETED
            )
        ) or 0

    total_questions_count = 0
    if lesson_ids:
        total_questions_count = await db.scalar(
            select(func.count())
            .select_from(ChatMessage)
            .join(ChatSession, ChatMessage.session_id == ChatSession.id)
            .where(ChatSession.lesson_id.in_(lesson_ids), ChatMessage.role == ChatRole.USER)
        ) or 0

    facts: list[GradedSubmissionFact] = []
    if lesson_ids:
        graded_result = await db.execute(
            select(GradingResult, Submission, Assignment)
            .join(Submission, GradingResult.submission_id == Submission.id)
            .join(Assignment, Submission.assignment_id == Assignment.id)
            .where(Assignment.lesson_id.in_(lesson_ids))
        )
        for result, submission, assignment in graded_result.all():
            percentage = (result.overall_score / result.max_score * 100) if result.max_score else 0.0
            facts.append(
                GradedSubmissionFact(
                    assignment_id=assignment.id,
                    assignment_title=assignment.title,
                    assignment_type=submission.type,
                    percentage=percentage,
                    course_level=course.level,
                    graded_at=result.graded_at,
                    error_annotations=result.error_annotations or [],
                )
            )

    overall_score = compute_overall_score([f.percentage for f in facts])
    skill_breakdown = compute_skill_breakdown(facts)
    grammar_weaknesses = compute_weaknesses(facts, category="grammar")
    vocabulary_weaknesses = compute_weaknesses(facts, category="vocabulary")

    return CourseAnalyticsOut(
        courseId=str(course.id),
        totalStudents=total_students,
        averageProgressPercent=average_progress_percent,
        completedLessonsTotal=completed_lessons_total,
        overallScore=overall_score,
        totalQuestionsAskedToAi=total_questions_count,
        skillBreakdown=skill_breakdown,
        grammarWeaknesses=grammar_weaknesses,
        vocabularyWeaknesses=vocabulary_weaknesses,
    )




# ---------------------------------------------------------------------------
# Round 16 (R16-D08): the questions students asked the AI tutor in a course (Requirements 2.2 "Xem log câu hỏi học viên
# hỏi AI trợ giảng") and the answers they disliked/reported (Requirements 7 "log lại các câu hỏi AI trả lời sai/bị dislike
# để review"). Read-only. The student's identity is deliberately NOT returned: the purpose is to see where a class gets
# stuck, not to monitor individuals. Course owner Teacher or Admin only (same rule as the course analytics).
async def get_course_ai_questions(
    db: AsyncSession, *, course_id: uuid.UUID, user: User, only_flagged: bool = False, limit: int = 50, offset: int = 0
) -> dict:
    from sqlalchemy import text

    course = await db.get(Course, course_id)
    if course is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy khóa học.")
    _assert_can_manage_course_analytics(course, user)
    limit = max(1, min(int(limit), 200))
    offset = max(0, int(offset))
    flagged = "and (f.rating = 'dislike' or coalesce(f.reported_flag, false))" if only_flagged else ""
    base = f"""
        from chat_messages um
        join chat_sessions s on s.id = um.session_id
        join lessons l on l.id = s.lesson_id
        left join lateral (
            select a.id, a.content, a.cited_pages from chat_messages a
            where a.session_id = um.session_id and a.role = 'assistant' and a.created_at >= um.created_at
            order by a.created_at limit 1
        ) am on true
        left join message_feedback f on f.message_id = am.id
        where l.course_id = :cid and um.role = 'user' {flagged}"""
    total = await db.scalar(text("select count(*) " + base), {"cid": course_id})
    rows = (
        await db.execute(
            text(
                "select um.id, um.content, um.created_at, l.id as lesson_id, l.title as lesson_title, "
                "left(am.content, 800) as answer, am.cited_pages, f.rating, coalesce(f.reported_flag, false) as reported "
                + base
                + " order by um.created_at desc limit :lim offset :off"
            ),
            {"cid": course_id, "lim": limit, "off": offset},
        )
    ).mappings().all()
    return {
        "courseId": str(course_id),
        "total": int(total or 0),
        "onlyFlagged": only_flagged,
        "items": [
            {
                "messageId": str(r["id"]),
                "question": r["content"],
                "askedAt": r["created_at"].isoformat() if r["created_at"] else None,
                "lessonId": str(r["lesson_id"]),
                "lessonTitle": r["lesson_title"],
                "answerExcerpt": r["answer"],
                "citedPages": r["cited_pages"] or [],
                "rating": r["rating"],
                "reported": bool(r["reported"]),
            }
            for r in rows
        ],
    }
