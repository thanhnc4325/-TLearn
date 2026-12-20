from enum import StrEnum


class UserRole(StrEnum):
    STUDENT = "student"
    TEACHER = "teacher"
    ADMIN = "admin"


class AccountStatus(StrEnum):
    """Self-registration restriction policy (ACCOUNT_ACTIVATION_IMPLEMENTATION_
    REPORT.md) — separate from `User.is_active` (authentication: can this
    account log in at all) on purpose: this is "has an Admin vouched for full
    role access yet". Deliberately only 2 values, not 3: there is no
    SUSPENDED here because `is_active=False` already fully suspends an
    account (blocks login entirely) — a 3rd value would just duplicate that
    existing mechanism. "Re-restrict an already-activated account" (task
    §3.6) is simply flipping this back to PENDING_ACTIVATION, not a new
    state. Only STUDENT/TEACHER are ever meaningfully gated by this; ADMIN
    always has full access regardless of this field's value (see
    `core/deps.py::require_active_role`/`get_current_active_user`)."""

    PENDING_ACTIVATION = "pending_activation"
    ACTIVE = "active"


class CourseLevel(StrEnum):
    BEGINNER = "beginner"
    INTERMEDIATE = "intermediate"
    ADVANCED = "advanced"


class SlideDeckStatus(StrEnum):
    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"


class SlideFileType(StrEnum):
    PDF = "pdf"
    PPTX = "pptx"
    MD = "md"


class FeedbackRating(StrEnum):
    LIKE = "like"
    DISLIKE = "dislike"


class ChatRole(StrEnum):
    USER = "user"
    ASSISTANT = "assistant"


class AssignmentType(StrEnum):
    WRITING = "writing"
    SPEAKING = "speaking"
    QUIZ = "quiz"


class SubmissionStatus(StrEnum):
    PENDING = "pending"
    GRADED = "graded"


class ProgressStatus(StrEnum):
    NOT_STARTED = "not_started"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"


class ErrorAnnotationType(StrEnum):
    GRAMMAR = "grammar"
    VOCABULARY = "vocabulary"
    SPELLING = "spelling"
    PUNCTUATION = "punctuation"
    PRONUNCIATION = "pronunciation"


class SupportRequestStatus(StrEnum):
    OPEN = "open"
    RESOLVED = "resolved"


class SpeakingSubmissionStatus(StrEnum):
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


class SpeakingSessionStatus(StrEnum):
    """AI Speaking Partner conversation session (SPEAKING_AI_IMPLEMENTATION_PLAN.md
    Phase 1) — deliberately only 2 values for v1: ENDED covers every
    termination reason (learner stopped, objectives met, turn/duration limit
    reached) alike; `SpeakingSession.end_reason` (free-text) carries which
    one, not a third enum value, since the reason is informational only and
    not branched on anywhere."""

    ACTIVE = "active"
    ENDED = "ended"



# --- Model Registry (SMS-PRE-1; docs/TLEARN_SMS_PRE_MODEL_REGISTRY_SPEC.md) -----------


class AiProvider(StrEnum):
    # Local only. Deliberately no openai/gemini members: paid APIs are prohibited.
    OLLAMA = "ollama"


class AiModelType(StrEnum):
    BASE = "base"
    FINE_TUNED = "fine_tuned"
    ADAPTER = "adapter"


class AiModelOrigin(StrEnum):
    EXTERNAL_PULL = "external_pull"
    TRAINING_OUTPUT = "training_output"
    TRAINING_CHECKPOINT = "training_checkpoint"


class AiModelStatus(StrEnum):
    REGISTERED = "registered"
    EVALUATING = "evaluating"
    EVALUATION_PASSED = "evaluation_passed"
    APPROVED = "approved"
    ACTIVE = "active"
    DISABLED = "disabled"
    REJECTED = "rejected"
    ARCHIVED = "archived"


class AiEvaluationStatus(StrEnum):
    NOT_EVALUATED = "not_evaluated"
    IN_PROGRESS = "in_progress"
    PASSED = "passed"
    FAILED = "failed"
    INCONCLUSIVE = "inconclusive"


class AiTask(StrEnum):
    TUTOR_CHAT = "tutor_chat"
    WRITING_GRADING = "writing_grading"
    SPEAKING_SUBMISSION_EVAL = "speaking_submission_eval"
    SPEAKING_PARTNER = "speaking_partner"


class AiResolutionMode(StrEnum):
    SETTINGS = "settings"  # legacy: settings.ollama_chat_model + the shared singleton
    REGISTRY = "registry"


class AiFallbackPolicy(StrEnum):
    NONE = "none"
    USE_DESIGNATED = "use_designated"


# --- Training data core (DS-1; docs/TLEARN_TRAINING_DATA_SOURCES_GAP_ANALYSIS.md) -------


class TrainingSourceType(StrEnum):
    STUDENT = "student"
    TEACHER = "teacher"
    EXTERNAL = "external"


class TrainingTaskType(StrEnum):
    ASR = "asr"
    SPEAKING_SCORING = "speaking_scoring"
    PRONUNCIATION = "pronunciation"
    DIALOGUE_EVALUATION = "dialogue_evaluation"


class TrainingSampleStatus(StrEnum):
    PENDING_TEACHER_REVIEW = "pending_teacher_review"
    PENDING_ADMIN = "pending_admin"
    NEEDS_CORRECTION = "needs_correction"
    APPROVED = "approved"
    REJECTED = "rejected"
    WITHDRAWN = "withdrawn"
    AUDIO_DELETED = "audio_deleted"  # Master 4.2 (D1): retention / erasure removed the audio


class TrainingConsentStatus(StrEnum):
    GRANTED = "granted"
    WITHDRAWN = "withdrawn"
    DECLINED = "declined"  # Master 4.2 (D11): append-only "no thanks", distinct from never answered


class TrainingReviewStage(StrEnum):
    TEACHER = "teacher"
    ADMIN = "admin"


class TrainingReviewDecision(StrEnum):
    SUBMITTED = "submitted"
    APPROVED = "approved"
    REJECTED = "rejected"
    NEEDS_CORRECTION = "needs_correction"


class TrainingDatasetVersionStatus(StrEnum):
    DRAFT = "draft"
    LOCKED = "locked"


class TrainingSplit(StrEnum):
    TRAIN = "train"
    VALIDATION = "validation"
    TEST = "test"


# --- External dataset import (DS-2) and teacher training tasks (DS-3) ---------------------


class ExternalImportStatus(StrEnum):
    UPLOADED = "uploaded"
    VALIDATING = "validating"
    VALIDATED = "validated"
    VALIDATION_FAILED = "validation_failed"
    APPROVED = "approved"
    REJECTED = "rejected"


class ExternalFileKind(StrEnum):
    AUDIO = "audio"
    ANNOTATION = "annotation"


class ExternalRecordStatus(StrEnum):
    VALID = "valid"
    INVALID = "invalid"
    DUPLICATE = "duplicate"


class TeacherTaskKind(StrEnum):
    WORD = "word"
    SENTENCE = "sentence"
    DIALOGUE = "dialogue"
    PASSAGE = "passage"
    PRONUNCIATION = "pronunciation"
    OTHER = "other"


class TeacherTaskStatus(StrEnum):
    DRAFT = "draft"
    PUBLISHED = "published"
    CLOSED = "closed"
    CANCELLED = "cancelled"


class TeacherAssignmentStatus(StrEnum):
    ASSIGNED = "assigned"
    WITHDRAWN = "withdrawn"
