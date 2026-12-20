import uuid
from datetime import datetime

from pydantic import model_validator

from app.models.enums import SpeakingSubmissionStatus
from app.schemas.common import CamelModel
from app.schemas.speaking_content import PageInfoOut

# Fixed, explicit caveat — never varied per-request — surfaced alongside
# any text comparison so it is never mistaken for a pronunciation score.
# See speaking_service.py's `_build_text_comparison()`.
TEXT_COMPARISON_NOTE = (
    "Đây chỉ là so sánh văn bản giữa transcript và câu tham chiếu (text similarity), "
    "KHÔNG phải điểm đánh giá phát âm. Kết quả nhận dạng giọng nói (Vosk) có thể không "
    "chính xác hoàn toàn."
)


class TranscriptWordOut(CamelModel):
    word: str
    start: float
    end: float
    confidence: float


class TranscriptOut(CamelModel):
    text: str
    words: list[TranscriptWordOut] | None = None
    duration_seconds: float
    language: str = "en-US"


class SpeakingRubricItemOut(CamelModel):
    category: str
    score: float
    max_score: float
    feedback: str


class ScoringTokenOut(CamelModel):
    text: str
    matched: bool


class WordMatchOut(CamelModel):
    """Exact Word Matching (50 points): a TEXT comparison of the recognised transcript with the reference sentence. Never a pronunciation score."""

    applicable: bool
    reason: str | None = None
    reference_text: str
    reference_word_count: int
    transcript_word_count: int
    matched_words: int
    score: float
    max_score: float
    reference_tokens: list[ScoringTokenOut]
    transcript_tokens: list[ScoringTokenOut]
    note: str


class RubricContributionOut(CamelModel):
    category: str
    raw_score: float
    raw_max: float
    contribution: float
    contribution_max: float


class RubricPartOut(CamelModel):
    score: float
    max_score: float
    items: list[RubricContributionOut]


class ScoringBreakdownOut(CamelModel):
    """Present ONLY on evaluations produced by scoring version `exact_match_v2`; absent (null) on every earlier result, which keeps its stored 100-point rubric score."""

    version: str
    basis: str
    final_score: float
    max_score: float
    word_match: WordMatchOut
    rubric: RubricPartOut


class SpeakingEvaluationOut(CamelModel):
    overall_score: float
    max_score: float
    rubric_breakdown: list[SpeakingRubricItemOut]
    overall_feedback: str
    grammar_notes: list[str]
    vocabulary_notes: list[str]
    fluency_notes: list[str]
    corrected_version: str
    strengths: list[str]
    suggestions: list[str]
    scoring: ScoringBreakdownOut | None = None
    # `exact_match_v2` when `scoring` is present, otherwise `legacy` (also for every result stored before v2 existed). Derived on read; stored results are never rewritten.
    scoring_version: str = "legacy"

    @model_validator(mode="after")
    def _derive_scoring_version(self) -> "SpeakingEvaluationOut":
        self.scoring_version = self.scoring.version if self.scoring is not None else "legacy"
        return self


class SpeakingSubmissionStatusOut(CamelModel):
    submission_id: uuid.UUID
    status: SpeakingSubmissionStatus


class TextComparisonOut(CamelModel):
    """Transcript-vs-reference text comparison only — labeled explicitly to
    never be confused with pronunciation accuracy (see TEXT_COMPARISON_NOTE
    above and speaking_service.py's `_build_text_comparison()`)."""

    transcript: str
    reference_text: str
    text_similarity: float
    words_missing: list[str]
    words_different: list[str]
    note: str


class SpeakingSubmissionOut(CamelModel):
    id: uuid.UUID
    user_id: uuid.UUID
    lesson_id: uuid.UUID | None = None
    topic: str
    topic_id: uuid.UUID | None = None
    reference_sentence_id: uuid.UUID | None = None
    reference_question_id: uuid.UUID | None = None
    status: SpeakingSubmissionStatus
    submitted_at: datetime
    transcript: TranscriptOut | None = None
    evaluation: SpeakingEvaluationOut | None = None
    text_comparison: TextComparisonOut | None = None
    processing_error: str | None = None


class SpeakingSubmissionHistoryItemOut(CamelModel):
    """Lighter-weight row for the history list — no full transcript/
    evaluation payload, to avoid an expensive/large list response; the
    detail view (GET /speaking/submissions/{id}, unchanged contract) still
    carries the full SpeakingSubmissionOut."""

    id: uuid.UUID
    topic: str
    topic_id: uuid.UUID | None = None
    reference_sentence_id: uuid.UUID | None = None
    reference_question_id: uuid.UUID | None = None
    status: SpeakingSubmissionStatus
    submitted_at: datetime
    overall_score: float | None = None
    scoring_version: str | None = None   # exact_match_v2 | legacy (None while there is no evaluation); derived on read, stored results are never rewritten
    review_status: str | None = None     # Teacher / Admin review stage (speaking_reviews); None for a submission made before routing existed


class SpeakingSubmissionHistoryPageOut(CamelModel):
    items: list[SpeakingSubmissionHistoryItemOut]
    page_info: PageInfoOut


# --- Pronunciation scoring (LOCAL-PRONUNCIATION-PROTOTYPE) ------------------
# EXPERIMENTAL — every numeric field below is unvalidated against human
# judgment (see SPEAKING_STAGE1_FEASIBILITY_REPORT.md). `status` is the
# field callers must branch on; never assume `alignment`/`phoneme`/
# `prosody` are populated just because the submission itself completed.

PRONUNCIATION_EXPERIMENTAL_LABEL = (
    "Experimental — chưa được kiểm định bằng người chấm"
)


class PronunciationWordOut(CamelModel):
    word: str
    start_frame: int
    end_frame: int
    align_score: float


class PronunciationAlignmentOut(CamelModel):
    words: list[PronunciationWordOut]
    mean_align_score: float
    emission_frames: int


class PronunciationPhonemeOut(CamelModel):
    decoded_phonemes: str
    raw_logit_frames: int


class PronunciationProsodyOut(CamelModel):
    mean_pitch_hz: float | None = None
    voiced_frame_ratio: float
    rms_energy: float


class PronunciationResultOut(CamelModel):
    """`status` values: "ok" (a result was computed), "insufficient_data"
    (no reference text, or alignment could not be computed for this
    audio), "dependencies_unavailable" (feature flag on, but this worker
    image lacks the optional ML dependencies), "error" (unexpected
    failure), "disabled" (feature flag off), "not_available" (never
    attempted — e.g. the submission isn't completed yet, or predates this
    feature). Never 404s for the common "nothing to show yet" cases —
    those are all represented as a `status` value instead."""

    status: str
    reference_text: str | None = None
    reason: str | None = None
    note: str | None = None
    alignment: PronunciationAlignmentOut | None = None
    phoneme: PronunciationPhonemeOut | None = None
    prosody: PronunciationProsodyOut | None = None
