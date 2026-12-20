"""Speaking evaluation — provider-agnostic via the shared ChatProvider
abstraction, exactly like grading_service.py's writing evaluation; no
second provider implementation is created here.

`evaluate_speaking()` requires an explicit `chat_provider` argument — no
default (2026-10-28 provider hardening). The production Speaking pipeline
(`speaking/pipeline.py`, LOCAL-AI-11C-3) always passes the local Ollama
provider (`get_ollama_chat_provider()`) at its call site, so this changes no
production behavior. `chat_provider` used to default to the real Gemini
chat provider (`gemini_chat_provider.get_chat_provider()`) whenever a caller
omitted it, which would have silently incurred real Gemini billing for any
future caller that simply forgot to pass it. Omitting `chat_provider` now
raises `TypeError` immediately instead.

Evaluation is transcript-only: grammar/vocabulary/fluency/content are
reliably assessable from text (same reasoning as writing grading).
Pronunciation, accent, and intonation are NOT assessed — Vosk's transcript
carries no phoneme-level or acoustic information, so the response schema
below has no pronunciation-score field at all. If Vosk's word-confidence
signal is low for some words, that is surfaced to the chat provider only
as a textual, explicitly-hedged hint (see `low_confidence_words` below) —
never as a numeric score sitting alongside grammar/vocabulary.

Scoring (LOCAL-RAG-11C-2, approved product decision): overall 100 points,
split as content/topic-relevance=40, grammar=25, vocabulary=20,
fluency=15. `fluency` here means textual coherence/completeness of the
transcript only — never speaking rate, intonation, or pronunciation
accuracy, none of which a text transcript can support. The model must
return exactly these four rubric categories, each once, with their fixed
max_score. On any validation failure (wrong/missing/duplicate category,
out-of-range score), this raises (never silently corrected or accepted),
and the caller (pipeline.py) already turns any exception here into a
FAILED submission — no separate error path is added here.

LOCAL-AI-11C-9B: `overall_score`/`max_score` (the rubric total) are no
longer requested from the model at all -- see `SpeakingEvaluationModelOutput`
below. `evaluate_speaking()` computes `overall_score` as the sum of the
four validated `SpeakingRubricItem.score` values and sets `max_score` to
the fixed `OVERALL_MAX_SCORE` constant, then constructs the public
`SpeakingEvaluation` result from that -- eliminating the two model failure
modes observed in LOCAL-AI-11C-8B (self-reported overall_score not
matching its own rubric sum, and self-reported max_score not equal to
100). `SYSTEM_PROMPT_TEMPLATE` below still describes the full 100-point
rubric in its instructions to the model (intentionally unchanged in this
phase), but the JSON schema actually enforced on the model's output
(`SpeakingEvaluationModelOutput`) no longer includes these two fields;
Pydantic's default `extra="ignore"` means any `overall_score`/`max_score`
the model still emits despite the prompt is silently dropped during
parsing, not an error."""

from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, model_validator

from app.core.rate_limit import check_and_increment_ai_quota
import logging

from app.services.ai import gpu_guard
from app.services.ai.chat_provider import ChatProvider
from app.services.ai.ollama_chat_provider import OllamaSchemaError
from app.services.speaking.exact_scoring import ScoringBreakdown

logger = logging.getLogger("tlearn.speaking_eval")

MAX_FORMAT_RETRIES = 1   # Round 9: ONE bounded re-ask for a malformed (not wrong-valued) answer; never more, never another model, never another quota unit

RUBRIC_MAX_SCORES: dict[str, float] = {
    "content": 40,
    "grammar": 25,
    "vocabulary": 20,
    "fluency": 15,
}
OVERALL_MAX_SCORE = 100

SYSTEM_PROMPT_TEMPLATE = """Bạn là giám khảo chấm bài nói tiếng Anh của nền tảng TLearn, \
đang đánh giá phần trả lời cho chủ đề "{topic}".

Học viên đã ghi âm câu trả lời; bản ghi dưới đây là transcript do công cụ nhận dạng giọng \
nói (Vosk) tạo ra — đây CHỈ là văn bản, không đi kèm thông tin về âm thanh gốc.

THANG ĐIỂM BẮT BUỘC (tổng {overall_max} điểm, chia đúng 4 tiêu chí sau, mỗi tiêu chí xuất \
hiện đúng một lần trong rubric_breakdown):
- "content" (tối đa {content_max} điểm): nội dung và mức độ bám sát chủ đề "{topic}".
- "grammar" (tối đa {grammar_max} điểm): ngữ pháp trong transcript.
- "vocabulary" (tối đa {vocabulary_max} điểm): từ vựng sử dụng.
- "fluency" (tối đa {fluency_max} điểm): CHỈ độ mạch lạc/liền mạch của NỘI DUNG văn bản \
(cấu trúc câu, chuyển ý, độ đầy đủ ý) — TUYỆT ĐỐI không suy diễn tốc độ nói, ngữ điệu, hay \
độ chính xác phát âm từ transcript văn bản.

YÊU CẦU:
- Với mỗi tiêu chí trong rubric_breakdown: trả đúng category (một trong 4 tên trên), score \
(trong khoảng từ 0 đến điểm tối đa của tiêu chí đó), max_score (đúng bằng điểm tối đa của \
tiêu chí đó), và feedback giải thích điểm đó dựa trên nội dung thật trong transcript — \
KHÔNG bịa chi tiết không có trong transcript.
- overall_score PHẢI bằng đúng tổng 4 điểm thành phần ở trên — không tự làm tròn hay chỉnh \
lệch tổng.
- Ngoài ra, vẫn cung cấp: ngữ pháp (grammar_notes), từ vựng (vocabulary_notes), độ trôi \
chảy/mạch lạc (fluency_notes), bản trả lời đã được sửa tốt hơn (corrected_version), điểm \
mạnh (strengths), gợi ý cải thiện (suggestions), và nhận xét tổng quan thân thiện \
(overall_feedback).

TUYỆT ĐỐI KHÔNG được đánh giá hoặc suy đoán về: phát âm (pronunciation), giọng (accent), \
ngữ điệu (intonation), hay độ chính xác âm vị (phoneme-level accuracy) — transcript văn \
bản không mang thông tin này, mọi nhận xét về các yếu tố đó đều không đáng tin cậy và \
không được phép đưa vào kết quả. TUYỆT ĐỐI không bịa nội dung không có trong transcript.
{confidence_hint}

TRANSCRIPT CỦA HỌC VIÊN:
{transcript}
"""

# Scoring version `exact_match_v2` (Exact Word Matching 50 + AI rubric 50). A SEPARATE prompt profile: the frozen production prompt above (and its hash, pinned by the serving
# contract tests) is not modified. Used only for submissions that have a reference sentence while the scoring flag is on. The rubric categories, maxima and output schema are unchanged.
PROMPT_PROFILE_V2 = "speaking_eval_v2_exact_match"

SYSTEM_PROMPT_TEMPLATE_V2 = """Bạn là giám khảo chấm bài nói tiếng Anh của nền tảng TLearn, \
đang đánh giá phần trả lời cho chủ đề "{topic}".

Học viên đã ghi âm; bản ghi dưới đây là transcript do công cụ nhận dạng giọng nói (Vosk) tạo ra — \
đây CHỈ là văn bản, có thể sai ở một số từ, và không đi kèm thông tin về âm thanh gốc.
{reference_block}
THANG ĐIỂM BẮT BUỘC (đúng 4 tiêu chí, mỗi tiêu chí xuất hiện đúng một lần trong rubric_breakdown):
- "content" (tối đa {content_max} điểm): mức độ liên quan với chủ đề/yêu cầu bài tập và thông tin người học THỰC SỰ thể hiện trong transcript.
- "grammar" (tối đa {grammar_max} điểm): ngữ pháp, dựa trên cấu trúc câu trong transcript.
- "vocabulary" (tối đa {vocabulary_max} điểm): từ vựng người học THỰC SỰ sử dụng trong transcript.
- "fluency" (tối đa {fluency_max} điểm): CHỈ độ mạch lạc, khả năng truyền đạt ý của NỘI DUNG văn bản — \
không suy diễn tốc độ nói, ngữ điệu hay phát âm.

NGUYÊN TẮC CHẤM:
- Việc khớp từng từ với câu tham chiếu đã được hệ thống tính riêng và độc lập. Vì vậy KHÔNG yêu cầu transcript \
phải giống nguyên văn câu tham chiếu, và KHÔNG trừ điểm chỉ vì một từ khác câu mẫu. Chấp nhận cách diễn đạt khác \
nếu phù hợp với yêu cầu bài tập.
- Transcript có thể có từ bị nhận dạng sai: KHÔNG tự sửa transcript, KHÔNG đoán học viên "định nói" gì, và KHÔNG \
suy luận rằng học viên phát âm sai chỉ từ lỗi nhận dạng.
- KHÔNG tự nâng điểm để động viên. KHÔNG hạ cả bốn tiêu chí về 0 chỉ vì transcript không giống câu mẫu: hãy chấm \
đúng phần học viên thực sự thể hiện được.
- Nếu transcript thực sự không thể hiểu hoặc không đủ dữ liệu, hãy nói rõ điều đó trong nhận xét và phản ánh trong \
điểm tiêu chí tương ứng. TUYỆT ĐỐI không bịa nội dung học viên chưa nói.
- Với mỗi tiêu chí: trả đúng category, score (từ 0 đến điểm tối đa của tiêu chí đó), max_score (đúng bằng điểm tối đa) \
và feedback giải thích điểm dựa trên nội dung thật trong transcript. Không cần trả tổng điểm: hệ thống tự tính.
- Ngoài ra cung cấp: ngữ pháp (grammar_notes), từ vựng (vocabulary_notes), độ mạch lạc (fluency_notes), bản trả \
lời đã sửa tốt hơn (corrected_version), điểm mạnh (strengths), gợi ý cải thiện (suggestions), nhận xét tổng quan \
thân thiện, trung thực và khích lệ (overall_feedback).

TUYỆT ĐỐI KHÔNG đánh giá hoặc suy đoán về phát âm, giọng, ngữ điệu hay độ chính xác âm vị: transcript văn bản \
không mang thông tin này.
{confidence_hint}

TRANSCRIPT CỦA HỌC VIÊN:
{transcript}
"""

_REFERENCE_BLOCK_TEMPLATE = """
CÂU THAM CHIẾU CỦA BÀI TẬP (chỉ để biết bài tập yêu cầu gì, không phải đáp án bắt buộc): "{reference}"
"""

_CONFIDENCE_HINT_TEMPLATE = """
LƯU Ý THẬN TRỌNG (không phải điểm phát âm): công cụ nhận dạng giọng nói có độ tin cậy \
thấp khi nhận diện các từ sau: {words}. Đây có thể do phát âm không rõ, nhiễu nền, hoặc \
từ hiếm — chỉ là một tín hiệu rất yếu, không được biến thành nhận xét về phát âm hay \
chấm điểm phát âm."""


class SpeakingRubricItem(BaseModel):
    category: Literal["content", "grammar", "vocabulary", "fluency"]
    score: float
    max_score: float
    feedback: str

    @model_validator(mode="after")
    def _validate_against_fixed_rubric(self) -> "SpeakingRubricItem":
        expected_max = RUBRIC_MAX_SCORES[self.category]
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


class SpeakingEvaluationModelOutput(BaseModel):
    """LOCAL-AI-11C-9B: the actual response_model passed to the chat
    provider for Speaking evaluation. Deliberately excludes `overall_score`
    and `max_score` (the rubric total) -- those are a pure arithmetic/fixed
    -constant consequence of the four validated rubric items below, not a
    judgment the model needs to make. See module docstring for why."""

    rubric_breakdown: list[SpeakingRubricItem]
    overall_feedback: str
    grammar_notes: list[str]
    vocabulary_notes: list[str]
    fluency_notes: list[str]
    corrected_version: str
    strengths: list[str]
    suggestions: list[str]
    # Deliberately no pronunciation/accent/intonation field — see module
    # docstring; transcript-only evaluation cannot assess these honestly.

    @model_validator(mode="after")
    def _validate_rubric_completeness(self) -> "SpeakingEvaluationModelOutput":
        categories = sorted(item.category for item in self.rubric_breakdown)
        expected_categories = sorted(RUBRIC_MAX_SCORES.keys())
        if categories != expected_categories:
            raise ValueError(
                f"rubric_breakdown must contain exactly these categories once each: "
                f"{expected_categories}; got {categories}."
            )
        return self


class SpeakingEvaluation(BaseModel):
    overall_score: float
    max_score: float
    rubric_breakdown: list[SpeakingRubricItem]
    overall_feedback: str
    grammar_notes: list[str]
    vocabulary_notes: list[str]
    fluency_notes: list[str]
    corrected_version: str
    strengths: list[str]
    suggestions: list[str]
    # Deliberately no pronunciation/accent/intonation field — see module
    # docstring; transcript-only evaluation cannot assess these honestly.

    # Scoring version `exact_match_v2` only. ABSENT in every evaluation stored before it existed (those keep `overall_score` = the rubric sum and are never recomputed).
    scoring: ScoringBreakdown | None = None

    @model_validator(mode="after")
    def _validate_rubric_completeness_and_total(self) -> "SpeakingEvaluation":
        if self.max_score != OVERALL_MAX_SCORE:
            raise ValueError(f"max_score must be {OVERALL_MAX_SCORE}, got {self.max_score}.")
        categories = sorted(item.category for item in self.rubric_breakdown)
        expected_categories = sorted(RUBRIC_MAX_SCORES.keys())
        if categories != expected_categories:
            raise ValueError(
                f"rubric_breakdown must contain exactly these categories once each: "
                f"{expected_categories}; got {categories}."
            )
        computed_total = sum(item.score for item in self.rubric_breakdown)
        if self.scoring is None:
            if abs(computed_total - self.overall_score) > 0.01:
                raise ValueError(
                    f"overall_score ({self.overall_score}) does not match the sum of rubric "
                    f"scores ({computed_total})."
                )
            return self
        # exact_match_v2: the total is the authoritative final score, and the stored raw rubric scores must be exactly the model's
        if abs(self.scoring.final_score - self.overall_score) > 0.01:
            raise ValueError(f"overall_score ({self.overall_score}) does not match scoring.final_score ({self.scoring.final_score}).")
        raw = {i.category: i.raw_score for i in self.scoring.rubric.items}
        if raw != {item.category: item.score for item in self.rubric_breakdown}:
            raise ValueError("scoring.rubric raw scores do not match rubric_breakdown.")
        return self


_FORMAT_REPAIR_NOTICE = """

[THÔNG BÁO HỆ THỐNG — LẦN TRẢ LỜI TRƯỚC KHÔNG HỢP LỆ ({kind}): {problems}]
Hãy chấm lại bài này và trả về TOÀN BỘ kết quả dưới dạng MỘT đối tượng JSON hợp lệ, không thêm chữ nào ngoài JSON. rubric_breakdown PHẢI có đúng 4 phần tử, mỗi category trong ["content", "grammar", "vocabulary", "fluency"] xuất hiện ĐÚNG MỘT LẦN (không lặp "grammar", không thiếu, không thêm category khác), score trong [0, max_score] và max_score đúng bằng 40 / 25 / 20 / 15. Các ghi chú ngữ pháp / từ vựng / mạch lạc đi vào grammar_notes, vocabulary_notes, fluency_notes — KHÔNG tạo thêm phần tử rubric cho chúng. Giữ câu trả lời ngắn gọn để không bị cắt."""


def _count_format_event(outcome: str) -> None:
    """Best-effort counters (Redis hash) for the reliability report; never raises, never carries content."""
    try:
        import asyncio

        from app.core.rate_limit import get_redis

        async def _incr() -> None:
            try:
                await get_redis().hincrby("ai:speaking:format", outcome, 1)
            except Exception:  # noqa: BLE001
                pass

        asyncio.get_running_loop().create_task(_incr())
    except Exception:  # noqa: BLE001
        pass


def _attempt_open(log: list[dict] | None, attempt_no: int, retry_reason: str | None = None) -> dict | None:
    """Starts an attempt record (Round 10 audit). The record is appended BEFORE the model call, so a worker crash in the middle leaves an
    'interrupted' attempt instead of nothing. Content-free: only the attempt number, reason code, problem codes and timestamps."""
    if log is None:
        return None
    entry = {"attempt_no": attempt_no, "kind": "initial" if attempt_no == 1 else "format_retry", "retry_reason": retry_reason, "problems": [],
             "started_at": datetime.now(UTC), "completed_at": None, "outcome": "interrupted", "failure_reason": None}
    log.append(entry)
    return entry


def _attempt_close(entry: dict | None, outcome: str, *, problems: list[str] | None = None, failure_reason: str | None = None) -> None:
    if entry is None:
        return
    entry.update(completed_at=datetime.now(UTC), outcome=outcome, problems=[str(p)[:200] for p in (problems or [])][:10],
                 failure_reason=(failure_reason or None) and failure_reason[:300])


async def _generate_with_bounded_retry(chat_provider: ChatProvider, *, system_prompt: str, transcript_text: str, user_id: str, attempt_log: list[dict] | None = None):  # noqa: ANN202
    """First attempt; if (and only if) the model's answer is malformed (invalid JSON, truncated, or schema-invalid such as a duplicate rubric category) ask the SAME provider once more with the
    SAME prompt plus a description of what was wrong. Quota is not touched here, the model is not changed, nothing is repaired locally, and a second malformed answer is a failure.
    `attempt_log` (optional) receives one content-free record per model call for the append-only audit; it never changes behaviour."""
    first_entry = _attempt_open(attempt_log, 1)
    try:
        out = await chat_provider.generate_structured(system_prompt=system_prompt, user_prompt=transcript_text, response_model=SpeakingEvaluationModelOutput, user_id=user_id)
        _attempt_close(first_entry, "valid")
        _count_format_event("first_ok")
        return out
    except OllamaSchemaError as first:
        _attempt_close(first_entry, "malformed", problems=[first.kind, *first.problems], failure_reason=f"malformed:{first.kind}")
        _count_format_event("first_malformed")
        if MAX_FORMAT_RETRIES < 1:
            raise
        logger.warning("speaking evaluation: malformed model output (%s: %s); one bounded retry with the same model", first.kind, "; ".join(first.problems)[:300])
        notice = _FORMAT_REPAIR_NOTICE.format(kind=first.kind, problems="; ".join(first.problems)[:300])
        retry_entry = _attempt_open(attempt_log, 2, first.kind if first.kind in ("invalid_json", "truncated", "schema") else "schema")
        try:
            await gpu_guard.pause_between_attempts()
            out = await chat_provider.generate_structured(system_prompt=system_prompt, user_prompt=transcript_text + notice, response_model=SpeakingEvaluationModelOutput, user_id=user_id)
        except OllamaSchemaError as second:
            _attempt_close(retry_entry, "malformed", problems=[second.kind, *second.problems], failure_reason=f"malformed:{second.kind}")
            _count_format_event("retry_malformed")
            logger.warning("speaking evaluation: the retry was malformed too; the evaluation fails (nothing is repaired or invented)")
            raise
        except Exception as exc:
            _attempt_close(retry_entry, "failed", failure_reason=type(exc).__name__)
            raise
        _attempt_close(retry_entry, "valid")
        _count_format_event("retry_ok")
        return out
    except Exception as exc:
        _attempt_close(first_entry, "failed", failure_reason=type(exc).__name__)   # timeouts/connection/HTTP errors are never retried
        raise


async def evaluate_speaking(
    *,
    topic: str,
    transcript_text: str,
    low_confidence_words: list[str],
    user_id: str,
    chat_provider: ChatProvider,
    charge_quota: bool = True,
    prompt_profile: str = "production",
    reference_text: str | None = None,
    attempt_log: list[dict] | None = None,
) -> SpeakingEvaluation:
    # `charge_quota=False` exists ONLY for the internal evaluation CLI (decision E-6: benchmark
    # runs never consume a student's daily AI quota). Every production call site leaves the
    # default (True); it is deliberately not reachable from any HTTP endpoint or request model.
    if prompt_profile not in ("production", PROMPT_PROFILE_V2):
        raise ValueError(f"unknown prompt profile {prompt_profile!r}")    # before any quota is charged
    if charge_quota:
        await check_and_increment_ai_quota(user_id)

    confidence_hint = ""
    if low_confidence_words:
        confidence_hint = _CONFIDENCE_HINT_TEMPLATE.format(
            words=", ".join(low_confidence_words[:5])
        )

    if prompt_profile == PROMPT_PROFILE_V2:
        system_prompt = SYSTEM_PROMPT_TEMPLATE_V2.format(
            topic=topic,
            reference_block=_REFERENCE_BLOCK_TEMPLATE.format(reference=reference_text.strip()) if (reference_text or "").strip() else "",
            confidence_hint=confidence_hint,
            transcript=transcript_text,
            content_max=RUBRIC_MAX_SCORES["content"],
            grammar_max=RUBRIC_MAX_SCORES["grammar"],
            vocabulary_max=RUBRIC_MAX_SCORES["vocabulary"],
            fluency_max=RUBRIC_MAX_SCORES["fluency"],
        )
    elif prompt_profile == "production":
        system_prompt = SYSTEM_PROMPT_TEMPLATE.format(
            topic=topic,
            confidence_hint=confidence_hint,
            transcript=transcript_text,
            overall_max=OVERALL_MAX_SCORE,
            content_max=RUBRIC_MAX_SCORES["content"],
            grammar_max=RUBRIC_MAX_SCORES["grammar"],
            vocabulary_max=RUBRIC_MAX_SCORES["vocabulary"],
            fluency_max=RUBRIC_MAX_SCORES["fluency"],
        )
    else:
        raise ValueError(f"unknown prompt profile {prompt_profile!r}")
    model_output = await _generate_with_bounded_retry(chat_provider, system_prompt=system_prompt, transcript_text=transcript_text, user_id=user_id, attempt_log=attempt_log)
    # LOCAL-AI-11C-9B: overall_score/max_score are computed here, never
    # requested from the model -- see SpeakingEvaluationModelOutput's
    # docstring and the module docstring above.
    computed_overall_score = sum(item.score for item in model_output.rubric_breakdown)
    return SpeakingEvaluation(
        overall_score=computed_overall_score,
        max_score=OVERALL_MAX_SCORE,
        rubric_breakdown=model_output.rubric_breakdown,
        overall_feedback=model_output.overall_feedback,
        grammar_notes=model_output.grammar_notes,
        vocabulary_notes=model_output.vocabulary_notes,
        fluency_notes=model_output.fluency_notes,
        corrected_version=model_output.corrected_version,
        strengths=model_output.strengths,
        suggestions=model_output.suggestions,
    )
