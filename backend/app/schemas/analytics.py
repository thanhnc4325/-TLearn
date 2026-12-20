from app.schemas.common import CamelModel


class SkillScoreOut(CamelModel):
    skill: str  # Listening | Speaking | Reading | Writing
    score: float
    benchmark: float


class WeeklyStudyHoursOut(CamelModel):
    day: str
    hours: float


class MistakeFrequencyOut(CamelModel):
    id: str
    category: str  # grammar | vocabulary
    topic: str
    error_count: int
    last_encountered: str
    example: str
    suggestion: str


class LearningRecommendationOut(CamelModel):
    id: str
    title: str
    type: str  # lesson | practice | review
    reason: str
    link_url: str
    priority: str  # high | medium | low


class StudentAnalyticsOut(CamelModel):
    user_id: str
    overall_score: float
    total_study_hours: float
    completed_lessons_count: int
    total_questions_asked_to_ai: int
    skill_breakdown: list[SkillScoreOut]
    weekly_hours: list[WeeklyStudyHoursOut]
    grammar_weaknesses: list[MistakeFrequencyOut]
    vocabulary_weaknesses: list[MistakeFrequencyOut]
    recommendations: list[LearningRecommendationOut]


class ProgressOut(CamelModel):
    lesson_id: str
    status: str
    completed_at: str | None = None


class CourseAnalyticsOut(CamelModel):
    """Class-level (Teacher) analytics — same rule-based, real-data-only
    engine as StudentAnalyticsOut, aggregated across every enrolled student
    in one course instead of one student across all their courses. Same
    honesty rule applies: no activity-duration tracking exists, so no
    total_study_hours/weekly_hours field is fabricated here (simply
    omitted, unlike StudentAnalyticsOut which keeps them at 0.0/[] for API
    shape compatibility with existing frontend code — this is a new
    endpoint with no prior shape to preserve)."""

    course_id: str
    total_students: int
    average_progress_percent: float
    completed_lessons_total: int
    overall_score: float
    total_questions_asked_to_ai: int
    skill_breakdown: list[SkillScoreOut]
    grammar_weaknesses: list[MistakeFrequencyOut]
    vocabulary_weaknesses: list[MistakeFrequencyOut]
