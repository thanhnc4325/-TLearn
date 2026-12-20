"""Pure rules of the Speaking review stage (no database, no network)."""
from __future__ import annotations

from app.models.enums import UserRole

REVIEW_LABEL = "SINGLE_TEACHER_REVIEW"                     # one Teacher who saw the AI score: never a gold label
MAX_AI_ATTEMPTS = 5
MAX_REVIEW_ROUNDS = 5

# criterion -> maximum (the existing Speaking rubric; the database repeats the limits as CHECKs)
RUBRIC = {"content": 40, "grammar": 25, "vocabulary": 20, "fluency": 15}

LABELS = {
    "ai_score_agree": "Đồng ý với điểm AI",
    "ai_score_too_high": "AI chấm cao hơn thực tế",
    "ai_score_too_low": "AI chấm thấp hơn thực tế",
    "transcript_accurate": "Transcript chính xác",
    "transcript_errors": "Transcript có lỗi nhận dạng",
    "audio_clear": "Âm thanh rõ",
    "audio_noisy": "Âm thanh nhiễu",
    "off_topic": "Lạc đề",
}
# at most one label of each group
EXCLUSIVE = (("ai_score_agree", "ai_score_too_high", "ai_score_too_low"), ("transcript_accurate", "transcript_errors"), ("audio_clear", "audio_noisy"))

DECISIONS = {"APPROVE": "ADMIN_APPROVED", "REJECT": "ADMIN_REJECTED", "REQUEST_REVISION": "REVISION_REQUESTED"}
FINAL = ("ADMIN_APPROVED", "ADMIN_REJECTED")
TEACHER_OPEN = ("WAITING_FOR_TEACHER", "TEACHER_REVIEWING", "REVISION_REQUESTED")
ADMIN_OPEN = ("WAITING_FOR_ADMIN", "ADMIN_REVIEWING")
# states that only the backend moves on (the sweep looks at these, and at people who became unavailable)
AUTOMATIC = ("SUBMITTED", "AI_PROCESSING", "AI_EVALUATED", "TEACHER_ASSIGNMENT_FAILED", "TEACHER_REVIEW_COMPLETED", "ADMIN_ASSIGNMENT_FAILED")

FAILURES = {
    "ai_unavailable": "AI chưa chấm được bài này. Bản ghi âm đã được lưu, bạn có thể thử chấm lại.",
    "recording_unusable": "Bản ghi âm không dùng để chấm được. Hãy ghi âm và nộp bài mới.",
    "ai_result_missing": "Bài đã chấm xong nhưng không có dữ liệu đánh giá hợp lệ.",
    "routing_disabled": "Việc tự động phân công đang tắt nên bài chưa được chuyển.",
    "teacher_unavailable": "Tài khoản Giáo viên được chỉ định đang không hoạt động.",
    "admin_unavailable": "Tài khoản Admin được chỉ định đang không hoạt động.",
    "service_consent_not_effective": "Học viên chưa có đồng ý xử lý dữ liệu dịch vụ còn hiệu lực nên bài chưa được chuyển cho người khác xem.",
}

# Fixed texts written by the speaking pipeline when the RECORDING is the problem: scoring the same audio again cannot succeed.
_RECORDING_MESSAGES = ("Không thể xử lý file ghi âm", "Âm thanh im lặng", "File ghi âm không hợp lệ", "Không nhận dạng được nội dung nói", "Nội dung ghi âm quá ngắn")


class ReviewError(Exception):
    def __init__(self, code: str, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def is_routed(role: UserRole, *, enabled: bool) -> bool:
    """Every Student account, existing or new, has its Speaking submissions reviewed while routing is on. Derived from the role: nothing to enrol. It says nothing about AI-training consent,
    which is a separate decision of the Student and is only read by the dataset rules."""
    return enabled and role == UserRole.STUDENT


# status names written in the audit trail before migration o5f8h0j2l4n6 (append-only rows are never rewritten)
LEGACY_STATUS = {"DEMO_SUBMITTED": "SUBMITTED"}


def failure_code_for(processing_error: str | None) -> str:
    return "recording_unusable" if (processing_error or "").startswith(_RECORDING_MESSAGES) else "ai_unavailable"


def rubric_scores(evaluation: dict | None) -> dict[str, float]:
    """The four raw criterion scores of a stored AI evaluation (40/25/20/15 scale)."""
    ev = evaluation or {}
    items = ev.get("rubricBreakdown") or ev.get("rubric_breakdown") or []
    return {str(i["category"]): float(i["score"]) for i in items if isinstance(i, dict) and isinstance(i.get("score"), (int, float)) and i.get("category") in RUBRIC}


def score_difference(ai: dict[str, float], teacher: dict[str, float]) -> dict[str, float] | None:
    """Teacher minus AI, per criterion and in total, on the same raw rubric scale. None when the AI result has no complete rubric."""
    if set(ai) != set(RUBRIC):
        return None
    diff = {k: round(teacher[k] - ai[k], 2) for k in RUBRIC}
    diff["total"] = round(sum(teacher[k] for k in RUBRIC) - sum(ai.values()), 2)
    return diff


def check_review(scores: dict[str, float], labels: list[str], explanation: str, feedback: str) -> list[str]:
    """Validates a Teacher review; returns the de-duplicated labels."""
    for k, top in RUBRIC.items():
        v = scores.get(k)
        if not isinstance(v, (int, float)) or isinstance(v, bool) or not 0 <= v <= top:
            raise ReviewError("invalid_score", f"Điểm {k} phải nằm trong khoảng 0–{top}.", 422)
    clean = list(dict.fromkeys(labels))
    if not clean or any(x not in LABELS for x in clean):
        raise ReviewError("invalid_labels", "Hãy chọn ít nhất một nhãn hợp lệ.", 422)
    if any(len(set(g) & set(clean)) > 1 for g in EXCLUSIVE):
        raise ReviewError("conflicting_labels", "Các nhãn đã chọn mâu thuẫn với nhau.", 422)
    if len(explanation.strip()) < 10 or len(feedback.strip()) < 10:
        raise ReviewError("text_required", "Giải thích và nhận xét cần ít nhất 10 ký tự.", 422)
    return clean
