import uuid
from datetime import datetime

from app.models.enums import AssignmentType, ErrorAnnotationType, SubmissionStatus
from app.schemas.common import CamelModel


class QuizOptionOut(CamelModel):
    id: str
    text: str
    is_correct: bool | None = None


class QuizQuestionOut(CamelModel):
    id: str
    question: str
    options: list[QuizOptionOut]
    explanation: str
    correct_option_id: str


class AssignmentOut(CamelModel):
    id: uuid.UUID
    lesson_id: uuid.UUID
    course_id: uuid.UUID
    type: AssignmentType
    title: str
    instructions: str
    max_score: float
    word_count_min: int | None = None
    time_limit_minutes: int | None = None
    quiz_questions: list[QuizQuestionOut] | None = None
    due_notice: str | None = None


class AssignmentCreate(CamelModel):
    lesson_id: uuid.UUID
    type: AssignmentType
    title: str
    instructions: str = ""
    max_score: float = 100
    word_count_min: int | None = None
    time_limit_minutes: int | None = None
    quiz_questions: list[QuizQuestionOut] | None = None
    due_notice: str | None = None


class SubmitWritingRequest(CamelModel):
    content_text: str


class SubmitQuizRequest(CamelModel):
    answers: dict[str, str]


class RubricItemOut(CamelModel):
    category: str
    score: float
    max_score: float
    feedback: str


class ErrorAnnotationOut(CamelModel):
    original_text: str
    corrected_text: str
    error_type: ErrorAnnotationType
    explanation: str
    offset: int | None = None


class GradingResultOut(CamelModel):
    id: uuid.UUID
    submission_id: uuid.UUID
    assignment_id: uuid.UUID
    overall_score: float
    max_score: float
    summary_feedback: str
    rubric_breakdown: list[RubricItemOut]
    error_annotations: list[ErrorAnnotationOut]
    strengths: list[str]
    areas_for_improvement: list[str]
    teacher_override_score: float | None = None
    teacher_comment: str | None = None
    graded_at: datetime


class SubmissionOut(CamelModel):
    id: uuid.UUID
    assignment_id: uuid.UUID
    user_id: uuid.UUID
    type: AssignmentType
    content_text: str | None = None
    audio_blob_url: str | None = None
    quiz_answers: dict[str, str] | None = None
    submitted_at: datetime
    status: SubmissionStatus
    result: GradingResultOut | None = None


class OverrideScoreRequest(CamelModel):
    teacher_override_score: float
    teacher_comment: str | None = None


class TeacherSubmissionListItemOut(CamelModel):
    """Lean, list-view shape for Teacher/Admin's "submissions for this
    assignment" view — no nested rubric/error_annotations (see
    GradingResultOut via GET /submissions/{id}/result for the full detail
    a teacher opens to actually grade/override one submission)."""

    id: uuid.UUID
    user_id: uuid.UUID
    student_name: str
    student_email: str | None = None   # None: the student's login identity was archived (history kept)
    type: AssignmentType
    status: SubmissionStatus
    submitted_at: datetime
    overall_score: float | None = None
    max_score: float | None = None
    teacher_override_score: float | None = None
