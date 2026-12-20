"""AI Center (admin) schemas — AI_CENTER_IMPLEMENTATION_PLAN.md §2.
Deliberately read-mostly: the only mutation is the ingestion retry, which
re-enqueues the EXISTING `process_slide_deck_task` job (no new pipeline)."""

import uuid
from datetime import datetime

from pydantic import Field

from app.models.enums import SlideDeckStatus, SlideFileType
from app.schemas.common import CamelModel
from app.schemas.speaking_content import PageInfoOut


class AiOllamaStatusOut(CamelModel):
    reachable: bool
    error: str | None = None
    # Raw model names from Ollama's own `/api/tags` -- never filtered or
    # relabeled, so an operator sees exactly what Ollama reports.
    pulled_models: list[str] = Field(default_factory=list)
    chat_model_configured: str
    # None = UNKNOWN (Ollama unreachable, so /api/tags could not be read) --
    # never False in that case: "not pulled" is a claim only a successful
    # /api/tags response can support.
    chat_model_pulled: bool | None
    embedding_model_configured: str
    embedding_model_pulled: bool | None


class AiRedisStatusOut(CamelModel):
    reachable: bool
    error: str | None = None
    # None (not 0) whenever `reachable` is False -- "unknown", never a
    # fabricated zero.
    in_flight_requests: int | None = None
    waiting_requests: int | None = None


class AiWorkerStatusOut(CamelModel):
    """ARQ worker liveness, read from ARQ's own health-check key in Redis
    (`arq:queue:health-check`, rewritten by the worker every
    health_check_interval and expiring shortly after if the worker stops).
    `alive` is None -- unknown -- whenever Redis itself is unreachable."""

    alive: bool | None
    error: str | None = None
    raw_health: str | None = None
    jobs_completed: int | None = None
    jobs_failed: int | None = None
    jobs_retried: int | None = None
    jobs_ongoing: int | None = None
    queued_jobs: int | None = None


class AiEmbeddingIdentityOut(CamelModel):
    provider_name: str
    model: str
    embedding_version: str
    dimension: int


class AiOverviewOut(CamelModel):
    ollama: AiOllamaStatusOut
    redis: AiRedisStatusOut
    worker: AiWorkerStatusOut
    embedding_identity: AiEmbeddingIdentityOut

    documents_total: int
    documents_ready: int
    documents_processing: int
    documents_failed: int
    total_chunks: int
    total_embeddings: int
    total_speaking_submissions: int
    total_speaking_session_turns: int

    # §4.3 — no GPU/RAM collection mechanism exists in this codebase/
    # environment yet; explicitly marked unsupported rather than omitted
    # silently or faked, so the frontend can show "chưa hỗ trợ" instead of
    # a blank or a zero.
    gpu_ram_monitoring_supported: bool = False


class AiDocumentOut(CamelModel):
    id: uuid.UUID
    lesson_id: uuid.UUID
    lesson_title: str
    course_title: str
    file_type: SlideFileType
    status: SlideDeckStatus
    processing_error: str | None
    chunk_count: int
    created_at: datetime
    updated_at: datetime


class AiDocumentListOut(CamelModel):
    items: list[AiDocumentOut]
    page_info: PageInfoOut


class AiDocumentPagePreviewOut(CamelModel):
    page_number: int
    title: str
    extracted_text_preview: str


class AiDocumentDetailOut(CamelModel):
    document: AiDocumentOut
    pages: list[AiDocumentPagePreviewOut]
    embedding_status: str  # LessonEmbeddingStatus.value -- "ready"/"not_ready"/"no_chunks"
    embedding_total_chunks: int
    embedding_ready_chunks: int


class AiJobOut(CamelModel):
    id: uuid.UUID
    kind: str  # "document_ingestion" | "speaking_submission" | "speaking_session_turn"
    label: str
    status: str
    processing_error: str | None
    created_at: datetime


class AiJobListOut(CamelModel):
    items: list[AiJobOut]


class RagEvalRequest(CamelModel):
    lesson_id: uuid.UUID
    query: str = Field(min_length=1, max_length=2000)
    top_k: int = Field(default=5, ge=1, le=20)
    generate_answer: bool = False


class RagEvalRetrievedChunkOut(CamelModel):
    chunk_id: uuid.UUID
    page_number: int
    page_title: str
    chunk_text: str
    similarity: float


class RagEvalResultOut(CamelModel):
    lesson_id: uuid.UUID
    embedding_status: str  # LessonEmbeddingStatus.value
    embedding_total_chunks: int
    embedding_ready_chunks: int
    retrieved_chunks: list[RagEvalRetrievedChunkOut]
    # Only populated when `generateAnswer=true` was requested AND at least
    # one chunk was retrieved -- never a claim that retrieval quality,
    # answer quality, and "the system understood the document" are the
    # same thing (explicit task requirement).
    answer: str | None = None
    answer_error: str | None = None


class AiActivityPointOut(CamelModel):
    date: str  # ISO date (UTC)
    chat_questions: int
    speaking_submissions: int
    speaking_partner_turns: int


class AiCountOut(CamelModel):
    key: str
    count: int


class AiEmbeddingGroupOut(CamelModel):
    provider: str
    model: str
    embedding_version: str
    count: int


class AiAnalyticsOut(CamelModel):
    """Read-only AI usage analytics computed from existing rows. Anything the
    backend does not record is flagged unavailable, not estimated."""

    days: int
    activity: list[AiActivityPointOut]
    usage_by_feature: list[AiCountOut]  # within the window
    speaking_submission_outcomes: list[AiCountOut]  # within the window, by status
    speaking_turn_outcomes: list[AiCountOut]  # within the window, by status
    document_statuses: list[AiCountOut]  # all time, by status
    embeddings_by_identity: list[AiEmbeddingGroupOut]  # all time
    # Latency / per-request success are not stored anywhere (only written to
    # application logs), so these stay False rather than being invented.
    latency_available: bool = False
    request_log_available: bool = False
