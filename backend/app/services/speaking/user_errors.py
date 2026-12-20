"""Student-visible processing errors (Master 4.1.1, fix B).

`SpeakingSubmission.processing_error` and `SpeakingSessionTurn.processing_error` are shown to the STUDENT. Until now the pipelines stored `str(exc)`, so a provider failure leaked
infrastructure details such as "Could not connect to Ollama at http://host.docker.internal:11434". Rule implemented here, safe by default:

  * an exception that carries a message AUTHORED FOR STUDENTS is raised as `UserFacingError` (or is the quota 429 whose detail is already a student message) -> its text is shown;
  * EVERYTHING ELSE (provider/network errors, parsing errors, database errors, unexpected exceptions) -> one fixed generic message.

The technical detail is never lost: the pipelines log the full exception server-side (`logger.exception`) before they store this safe text.
"""
from __future__ import annotations

from fastapi import HTTPException

GENERIC_PROCESSING_ERROR = "Hệ thống chấm điểm AI tạm thời không khả dụng. Vui lòng thử lại sau."
MAX_LEN = 500


class UserFacingError(RuntimeError):
    """A failure whose message was written for the end user (no host names, URLs, paths, SQL or provider text). Subclass of RuntimeError so existing handlers keep working."""


AI_PAUSED_ERROR = "Máy chấm AI đang bận hoặc đang tạm nghỉ để hạ nhiệt. Bản ghi âm của bạn đã được lưu, hãy thử chấm lại sau vài phút."
AI_UNMONITORED_ERROR = "Máy chấm AI đang tạm dừng vì hệ thống chưa đọc được nhiệt độ của máy. Bản ghi âm của bạn đã được lưu, hãy thử chấm lại sau."
MALFORMED_AI_ERROR = "AI chưa trả về kết quả chấm đúng định dạng dù hệ thống đã tự thử lại một lần. Vui lòng nộp lại bài."


def is_malformed_ai_failure(exc: BaseException | None) -> bool:
    """True when the failure (or its direct cause) is a model answer that stayed malformed after the one bounded retry."""
    from app.services.ai.ollama_chat_provider import OllamaSchemaError

    return isinstance(exc, OllamaSchemaError) or isinstance(getattr(exc, "__cause__", None), OllamaSchemaError)


def ai_paused_message(exc: BaseException | None) -> str | None:
    """What the Student reads when the GPU guard stopped the scoring; None for every other failure."""
    from app.services.ai.gpu_guard import GpuUnmonitored, pause_of

    pause = pause_of(exc)
    return None if pause is None else AI_UNMONITORED_ERROR if isinstance(pause, GpuUnmonitored) else AI_PAUSED_ERROR


def user_safe_processing_error(exc: BaseException) -> str:
    """The only text that may be stored in a student-visible `processing_error`."""
    if is_malformed_ai_failure(exc):
        return MALFORMED_AI_ERROR
    if paused := ai_paused_message(exc):
        return paused
    if isinstance(exc, UserFacingError):
        return str(exc)[:MAX_LEN]
    if isinstance(exc, HTTPException) and exc.status_code == 429 and isinstance(exc.detail, str):   # the daily-quota message is authored for the student
        return exc.detail[:MAX_LEN]
    return GENERIC_PROCESSING_ERROR
