"""AI Speaking Partner — final session evaluation (Phase 5). Mirrors
`speaking_evaluation_service.py`'s own established, proven pattern
(fixed rubric categories, `overall_score` computed in code as the sum of
validated rubric items -- NEVER self-reported by the model, same
LOCAL-AI-11C-9B reasoning) but scoped to a WHOLE multi-turn conversation
transcript instead of one single-shot utterance.

Scope note (what this evaluates, and what it deliberately does not):
rubric categories are chosen to be exactly what a text transcript across
several turns can honestly support -- topic relevance, clarity/coherence,
grammar/vocabulary, and contextual responsiveness (whether the learner's
replies actually engaged with what the AI said, across turns -- a
genuinely NEW criterion that has no single-utterance equivalent). No
pronunciation/accent/intonation criterion, for the exact same reason
`speaking_evaluation_service.py` has none: Vosk's transcript carries no
phoneme-level or acoustic information.

Vosk-error vs. learner-error (explicit task requirement): each learner
turn's own low-confidence words (already stored per-turn in
`SpeakingSessionTurn.transcript_words`, see conversation_service.py) are
aggregated and surfaced to the model as a hedged hint, same
`_CONFIDENCE_HINT_TEMPLATE` technique as the single-shot evaluator --
never a pronunciation signal, only a reason to be lenient on grammar/
vocabulary judgments for specific words that speech recognition itself
may have gotten wrong."""

from typing import Literal

from pydantic import BaseModel, model_validator

from app.core.rate_limit import check_and_increment_ai_quota
from app.models.enums import ChatRole, SpeakingSubmissionStatus
from app.models.speaking import SpeakingSession, SpeakingSessionTurn
from app.services.ai.chat_provider import ChatProvider
from app.services.ai.ollama_chat_provider import require_gpu_for_scoring

SESSION_RUBRIC_MAX_SCORES: dict[str, float] = {
    "topic_relevance": 25,
    "clarity_coherence": 25,
    "grammar_vocabulary": 25,
    "contextual_responsiveness": 25,
}
SESSION_OVERALL_MAX_SCORE = 100


_SESSION_EVAL_SYSTEM_PROMPT = """Bạn là giám khảo đánh giá một PHIÊN HỘI THOẠI luyện nói tiếng \
Anh giữa học viên và AI (đóng vai {ai_role}), chủ đề: {topic}, trình độ {level}.

MỤC TIÊU LUYỆN TẬP CỦA PHIÊN NÀY: {objectives}
TIÊU CHÍ HOÀN THÀNH: {completion_criteria}

YÊU CẦU:
(a) Đánh giá theo 4 tiêu chí cố định (rubric_breakdown), mỗi tiêu chí tối đa {max_per_category} \
điểm: topic_relevance (mức độ bám sát chủ đề/tình huống), clarity_coherence (độ rõ ràng, mạch \
lạc), grammar_vocabulary (ngữ pháp và từ vựng), contextual_responsiveness (học viên có thực sự \
phản hồi đúng ngữ cảnh từng lượt AI nói, hay lặp lại/lạc đề liên tục).
(b) Xác định objectives_met/objectives_not_met: mục tiêu nào trong danh sách mục tiêu luyện tập \
trên đã thực sự đạt được qua hội thoại, mục tiêu nào chưa — dựa trên nội dung thật, không suy \
diễn.
(c) Đưa ra suggestions (gợi ý cải thiện cụ thể) và natural_phrasing_examples (ví dụ: học viên nói \
"X", cách nói tự nhiên hơn là "Y") — CHỈ dựa trên câu học viên thực sự đã nói trong transcript.
(d) overall_summary: nhận xét tổng quan ngắn, mang tính xây dựng.

QUAN TRỌNG: Vosk (công cụ nhận dạng giọng nói) có thể nhận dạng SAI một số từ — xem lưu ý thận \
trọng bên dưới nếu có. KHÔNG hạ điểm ngữ pháp/từ vựng chỉ vì một từ nằm trong danh sách đó — đó \
có thể là lỗi nhận dạng, không phải lỗi của học viên. TUYỆT ĐỐI không đánh giá phát âm/ngữ điệu — \
transcript không mang thông tin này.
{confidence_hint}

TOÀN BỘ HỘI THOẠI (AI và học viên, theo thứ tự thật):
{transcript}
"""

_CONFIDENCE_HINT_TEMPLATE = """
LƯU Ý THẬN TRỌNG (không phải điểm phát âm): trong suốt phiên, công cụ nhận dạng giọng nói có độ \
tin cậy thấp khi nhận diện các từ sau: {words}. Đây có thể do phát âm không rõ, nhiễu nền, hoặc \
từ hiếm — chỉ là tín hiệu rất yếu, không được biến thành nhận xét về phát âm."""


class SessionRubricItem(BaseModel):
    category: Literal[
        "topic_relevance", "clarity_coherence", "grammar_vocabulary", "contextual_responsiveness"
    ]
    score: float
    max_score: float
    feedback: str

    @model_validator(mode="after")
    def _validate_against_fixed_rubric(self) -> "SessionRubricItem":
        expected_max = SESSION_RUBRIC_MAX_SCORES[self.category]
        if self.max_score != expected_max:
            raise ValueError(
                f"Rubric category '{self.category}' must have max_score={expected_max}, "
                f"got {self.max_score}."
            )
        if self.score < 0 or self.score > expected_max:
            raise ValueError(
                f"Rubric category '{self.category}' score {self.score} is out of bounds "
                f"[0, {expected_max}]."
            )
        return self


class SpeakingSessionEvaluationModelOutput(BaseModel):
    """The actual response_model passed to the chat provider -- excludes
    `overall_score`/`max_score`, same LOCAL-AI-11C-9B reasoning as the
    single-shot evaluator: that total is pure arithmetic over the
    validated rubric, never a separate judgment the model makes."""

    rubric_breakdown: list[SessionRubricItem]
    objectives_met: list[str]
    objectives_not_met: list[str]
    suggestions: list[str]
    natural_phrasing_examples: list[str]
    overall_summary: str

    @model_validator(mode="after")
    def _validate_rubric_completeness(self) -> "SpeakingSessionEvaluationModelOutput":
        categories = sorted(item.category for item in self.rubric_breakdown)
        expected_categories = sorted(SESSION_RUBRIC_MAX_SCORES.keys())
        if categories != expected_categories:
            raise ValueError(
                f"rubric_breakdown must contain exactly these categories once each: "
                f"{expected_categories}; got {categories}."
            )
        return self


class SpeakingSessionEvaluation(BaseModel):
    overall_score: float
    max_score: float
    rubric_breakdown: list[SessionRubricItem]
    objectives_met: list[str]
    objectives_not_met: list[str]
    suggestions: list[str]
    natural_phrasing_examples: list[str]
    overall_summary: str

    @model_validator(mode="after")
    def _validate_rubric_completeness_and_total(self) -> "SpeakingSessionEvaluation":
        if self.max_score != SESSION_OVERALL_MAX_SCORE:
            raise ValueError(f"max_score must be {SESSION_OVERALL_MAX_SCORE}, got {self.max_score}.")
        categories = sorted(item.category for item in self.rubric_breakdown)
        expected_categories = sorted(SESSION_RUBRIC_MAX_SCORES.keys())
        if categories != expected_categories:
            raise ValueError(
                f"rubric_breakdown must contain exactly these categories once each: "
                f"{expected_categories}; got {categories}."
            )
        computed_total = sum(item.score for item in self.rubric_breakdown)
        if abs(computed_total - self.overall_score) > 0.01:
            raise ValueError(
                f"overall_score ({self.overall_score}) does not match the sum of rubric "
                f"scores ({computed_total})."
            )
        return self


class NoTurnsToEvaluateError(Exception):
    """Raised when a session has no COMPLETED learner turn at all (e.g.
    ended immediately after the opening line) -- there is nothing a text
    evaluation can honestly judge. Never produces a fabricated
    evaluation for this case; the caller (conversation_service.end_session())
    simply leaves `evaluation` as None."""


def _build_transcript_and_confidence_hint(
    turns: list[SpeakingSessionTurn], *, ai_role: str
) -> tuple[str, str]:
    lines = []
    low_confidence_words: list[str] = []
    for turn in turns:
        if turn.status != SpeakingSubmissionStatus.COMPLETED or not turn.content:
            continue
        speaker = ai_role if turn.role == ChatRole.ASSISTANT else "Học viên"
        lines.append(f"{speaker}: {turn.content}")
        if turn.role == ChatRole.USER and turn.transcript_words:
            for w in turn.transcript_words:
                if w.get("confidence", 1.0) < 0.5:
                    low_confidence_words.append(w["word"])

    transcript = "\n".join(lines) if lines else "(không có nội dung)"
    confidence_hint = (
        _CONFIDENCE_HINT_TEMPLATE.format(words=", ".join(sorted(set(low_confidence_words))[:20]))
        if low_confidence_words
        else ""
    )
    return transcript, confidence_hint


def _has_any_completed_learner_turn(turns: list[SpeakingSessionTurn]) -> bool:
    return any(
        t.role == ChatRole.USER and t.status == SpeakingSubmissionStatus.COMPLETED for t in turns
    )


async def evaluate_session(
    *,
    session: SpeakingSession,
    turns: list[SpeakingSessionTurn],
    chat_provider: ChatProvider,
) -> SpeakingSessionEvaluation:
    """Raises `NoTurnsToEvaluateError` if there is nothing honest to
    evaluate (no completed learner turn at all). Any `OllamaChatError`
    from `chat_provider` propagates unchanged -- the caller
    (`conversation_service.end_session()`) treats that as non-fatal to
    ending the session itself, same non-fatal philosophy as Phase 3's TTS."""
    if not _has_any_completed_learner_turn(turns):
        raise NoTurnsToEvaluateError(
            "Session has no completed learner turn; nothing to evaluate."
        )

    await require_gpu_for_scoring()
    await check_and_increment_ai_quota(str(session.user_id))

    scenario = session.scenario
    transcript, confidence_hint = _build_transcript_and_confidence_hint(
        turns, ai_role=scenario.get("ai_role", "AI")
    )
    system_prompt = _SESSION_EVAL_SYSTEM_PROMPT.format(
        ai_role=scenario.get("ai_role", "AI"),
        topic=session.topic,
        level=session.level.value,
        objectives="; ".join(scenario.get("learning_objectives", [])),
        completion_criteria=scenario.get("completion_criteria", ""),
        max_per_category=25,
        confidence_hint=confidence_hint,
        transcript=transcript,
    )

    model_output = await chat_provider.generate_structured(
        system_prompt=system_prompt,
        user_prompt=transcript,
        response_model=SpeakingSessionEvaluationModelOutput,
        user_id=str(session.user_id),
    )
    computed_overall_score = sum(item.score for item in model_output.rubric_breakdown)
    return SpeakingSessionEvaluation(
        overall_score=computed_overall_score,
        max_score=SESSION_OVERALL_MAX_SCORE,
        rubric_breakdown=model_output.rubric_breakdown,
        objectives_met=model_output.objectives_met,
        objectives_not_met=model_output.objectives_not_met,
        suggestions=model_output.suggestions,
        natural_phrasing_examples=model_output.natural_phrasing_examples,
        overall_summary=model_output.overall_summary,
    )
