"""Writing grading (Requirements §5.6) — quiz grading is pure rule-based and
lives in assignment_service.py, not here, since it needs no AI call. Reuses
the existing ChatProvider abstraction exactly like chat_service.py does.

Provider note (2026-10-28 provider hardening): `chat_provider` is a
REQUIRED, explicit argument — no default. It used to default to the real
Gemini chat provider (`gemini_chat_provider.get_chat_provider()`) whenever a
caller omitted it; the sole production caller (assignment_service.py's
submit_writing()) already always passes `get_ollama_chat_provider()`
explicitly, so this changes no production behavior — it only turns "a
future caller forgets to pass it" from a silent, real-money Gemini API call
into an immediate, unmistakable `TypeError` at the call site."""

from typing import Literal

from pydantic import BaseModel

from app.core.rate_limit import check_and_increment_ai_quota
from app.models.assignment import Assignment
from app.services.ai.chat_provider import ChatProvider
from app.services.ai.ollama_chat_provider import require_gpu_for_scoring

SYSTEM_PROMPT_TEMPLATE = """Bạn là giám khảo chấm bài viết tiếng Anh của nền tảng TLearn, \
đang chấm bài cho đề bài "{title}".

ĐỀ BÀI: {instructions}

TIÊU CHÍ CHẤM ĐIỂM (thang điểm tối đa {max_score}):
(a) Ngữ pháp (grammar) — thì, chia động từ, mạo từ, cấu trúc câu.
(b) Từ vựng (vocabulary) — độ đa dạng, phù hợp ngữ cảnh.
(c) Bố cục & mạch lạc (structure/coherence) — tổ chức ý, chuyển ý.
(d) Nội dung có bám sát đề bài hay không.

YÊU CẦU:
- Chấm điểm tổng (overall_score, thang {max_score}) và chia điểm theo 4 tiêu chí trên \
(rubric_breakdown).
- Liệt kê từng lỗi cụ thể tìm thấy (error_annotations): trích đúng đoạn text gốc, bản sửa, \
loại lỗi (chỉ dùng "grammar", "vocabulary", "spelling", hoặc "punctuation" — bài viết không \
có phát âm nên KHÔNG dùng loại lỗi "pronunciation").
- Liệt kê điểm mạnh (strengths) và điểm cần cải thiện (areas_for_improvement).
- Viết nhận xét tổng quan thân thiện, mang tính xây dựng (summary_feedback).

BÀI LÀM CỦA HỌC VIÊN:
{content}
"""


class WritingRubricItem(BaseModel):
    category: str
    score: float
    max_score: float
    feedback: str


class WritingErrorAnnotation(BaseModel):
    original_text: str
    corrected_text: str
    error_type: Literal["grammar", "vocabulary", "spelling", "punctuation"]
    explanation: str


class WritingGrade(BaseModel):
    overall_score: float
    summary_feedback: str
    rubric_breakdown: list[WritingRubricItem]
    error_annotations: list[WritingErrorAnnotation]
    strengths: list[str]
    areas_for_improvement: list[str]


async def grade_writing(
    *,
    assignment: Assignment,
    content_text: str,
    user_id: str,
    chat_provider: ChatProvider,
) -> WritingGrade:
    await require_gpu_for_scoring()
    await check_and_increment_ai_quota(user_id)

    system_prompt = SYSTEM_PROMPT_TEMPLATE.format(
        title=assignment.title,
        instructions=assignment.instructions,
        max_score=assignment.max_score,
        content=content_text,
    )
    return await chat_provider.generate_structured(
        system_prompt=system_prompt,
        user_prompt=content_text,
        response_model=WritingGrade,
        user_id=user_id,
    )
