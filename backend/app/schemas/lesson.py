import uuid
from datetime import datetime

from pydantic import Field

from app.models.enums import ProgressStatus, SlideDeckStatus
from app.schemas.common import CamelModel


class VocabularyItem(CamelModel):
    word: str
    phonetics: str
    definition: str
    example: str


class DialogueLine(CamelModel):
    speaker: str
    text: str
    translation: str


class GrammarFocus(CamelModel):
    rule: str
    explanation: str
    examples: list[str] = []


class SlidePageOut(CamelModel):
    id: uuid.UUID
    slide_deck_id: uuid.UUID
    page_number: int
    title: str
    extracted_text: str
    image_placeholder: str | None = Field(default=None, alias="imagePlaceholder")
    bullet_points: list[str] | None = None
    key_vocabulary: list[VocabularyItem] | None = None
    dialogue_example: list[DialogueLine] | None = None
    grammar_focus: GrammarFocus | None = None


class TeacherNoteOut(CamelModel):
    id: uuid.UUID
    slide_page_id: uuid.UUID
    page_number: int
    content: str
    updated_at: datetime


class TeacherNoteUpsert(CamelModel):
    content: str


class StudentNoteOut(CamelModel):
    id: uuid.UUID
    slide_page_id: uuid.UUID
    page_number: int
    content: str
    updated_at: datetime


class StudentNoteUpsert(CamelModel):
    content: str


class LessonSectionOut(CamelModel):
    id: uuid.UUID
    title: str
    start_page: int
    end_page: int
    is_completed: bool | None = None


class LessonSectionCreate(CamelModel):
    title: str
    start_page: int
    end_page: int
    order_index: int = 0


class LessonOut(CamelModel):
    id: uuid.UUID
    course_id: uuid.UUID
    title: str
    order_index: int
    description: str
    duration_minutes: int
    total_slides: int
    status: ProgressStatus
    sections: list[LessonSectionOut]
    slides: list[SlidePageOut]
    teacher_notes: dict[int, TeacherNoteOut]
    # Additive field — private per-student notes, only ever populated for the
    # requesting user's own notes (empty for Teacher/Admin, who have no
    # personal notes on a lesson). Existing frontend consumers that don't
    # know this field simply ignore it (CamelModel default).
    student_notes: dict[int, StudentNoteOut] = {}


class LessonSummaryOut(CamelModel):
    """Lightweight shape for course lesson lists — no slide payload."""

    id: uuid.UUID
    course_id: uuid.UUID
    title: str
    order_index: int
    description: str
    duration_minutes: int
    total_slides: int
    status: ProgressStatus


class LessonCreate(CamelModel):
    title: str
    description: str = ""
    duration_minutes: int = 0
    order_index: int = 0


class LessonUpdate(CamelModel):
    title: str | None = None
    description: str | None = None
    duration_minutes: int | None = None
    order_index: int | None = None


class SlideDeckStatusOut(CamelModel):
    slide_deck_id: uuid.UUID
    status: SlideDeckStatus
    processing_error: str | None = None
    total_pages: int


class SlideFeedbackRequest(CamelModel):
    page_number: int
    feedback: str  # "like" | "dislike" | "report"
