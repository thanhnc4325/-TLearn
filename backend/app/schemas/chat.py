import uuid
from datetime import datetime
from typing import Literal

from app.models.enums import ChatRole, FeedbackRating
from app.schemas.common import CamelModel


class SourceChunkOut(CamelModel):
    id: uuid.UUID
    page_number: int
    slide_title: str
    chunk_text: str
    similarity_score: float | None = None


class ChatMessageOut(CamelModel):
    id: uuid.UUID
    session_id: uuid.UUID
    role: ChatRole
    content: str
    cited_pages: list[int] | None = None
    sources: list[SourceChunkOut] | None = None
    suggested_questions: list[str] | None = None
    rating: FeedbackRating | None = None
    created_at: datetime
    # Derived, never stored (no schema change): an assistant message is always
    # "completed". A user message is "completed" once an assistant reply
    # follows it; otherwise "pending" while its request can still be running
    # (younger than chat_service.PENDING_WINDOW_SECONDS) and "failed" after.
    status: Literal["pending", "failed", "completed"] = "completed"


class ChatSessionOut(CamelModel):
    id: uuid.UUID
    lesson_id: uuid.UUID
    user_id: uuid.UUID
    title: str
    created_at: datetime
    updated_at: datetime
    messages: list[ChatMessageOut]


class ChatSendRequest(CamelModel):
    prompt: str
    current_slide_page: int | None = None
    # Client-generated UUIDs make the request idempotent: the client names the
    # session (when starting a new one) and its own question up front, so a
    # retry after a failure resends the SAME ids and the server reuses the
    # saved question instead of storing a duplicate. Both optional/additive.
    session_id: uuid.UUID | None = None
    message_id: uuid.UUID | None = None
    # LOCAL-AI-12E: optional, additive. Omitted or "default" -> unchanged
    # semantic top-5 retrieval. "full_lesson_summary" -> set only by an
    # explicit UI action (never inferred from `prompt` text) and switches
    # chat_service.send_chat_message() to retrieve every SlidePage of the
    # lesson instead of top-k chunks.
    mode: Literal["default", "full_lesson_summary"] | None = None


class ChatFeedbackRequest(CamelModel):
    rating: FeedbackRating
