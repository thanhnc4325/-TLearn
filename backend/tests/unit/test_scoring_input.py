"""The four verification words of a server-timed capture never reach the AI grader; the stored audio and transcript keep them. Synthetic transcripts that repeat the recognition patterns seen on DEV."""
import json
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.core.config import get_settings
from app.models.enums import SpeakingSubmissionStatus
from app.models.speaking import SpeakingSubmission
from app.services.speaking import scoring_input as si
from app.services.speaking.ai_scoring_service import request_for
from app.services.speaking.pipeline import process_speaking_submission
from app.services.speaking.scoring_execution import RunKind
from app.services.speaking.speaking_evaluation_service import SpeakingEvaluationModelOutput, evaluate_speaking
from app.services.speaking.vosk_transcription_service import TranscriptResult, TranscriptWord

SHORT = "hello my name is an and i live in hue"
LONG = ("on saturday morning i visited my grandmother in the countryside and we cooked lunch together in the afternoon i helped her water the flowers "
        "near the river and we talked about her childhood i felt relaxed because i do not see her very often next month i want to go back with my sister")


def say(text_, start=0.0, *, conf=0.9, step=0.4):
    """Words spoken one after another: 0.35 s each, every 0.4 s."""
    return [TranscriptWord(w, round(start + i * step, 2), round(start + i * step + 0.35, 2), conf) for i, w in enumerate(text_.split())]


def at(word, start, end, conf=0.95):
    return TranscriptWord(word, start, end, conf)


def kept(words, challenge, heard):
    out = si.split(words, challenge, heard)
    return " ".join(w.word for i, w in enumerate(words) if i not in out)


CHALLENGE = ["orange", "garden", "mirror", "pepper"]
CLEAN = [at("orange", 0.5, 0.9), at("garden", 1.3, 1.7), at("mirror", 5.6, 6.0), at("pepper", 6.4, 6.8)]


@pytest.mark.parametrize("answer", [SHORT, LONG])
def test_clearly_recognised_words_are_left_out_and_the_answer_is_complete(answer):
    assert kept(CLEAN + say(answer, 8.0), CHALLENGE, CLEAN) == answer


@pytest.mark.parametrize("answer", [SHORT, LONG])
def test_misheard_words_are_found_by_time_not_by_spelling(answer):
    heard = [at("lemon", 0.5, 1.0), at("napkin", 1.3, 1.9), at("violin", 5.6, 6.1), at("river", 6.4, 6.9)]            # the closed-vocabulary pass
    words = [at("lamb", 0.5, 0.75, 0.6), at("and", 0.78, 1.0, 0.4), at("app", 1.3, 1.55, 0.5), at("kid", 1.58, 1.9, 0.5), at("my", 5.6, 5.75), at("lady", 5.78, 6.1), at("remote", 6.4, 6.9)]
    assert kept(words + say(answer, 8.0), ["lemon", "napkin", "violin", "river"], heard) == answer                     # the later "river" of the LONG answer stays


def test_a_word_of_the_answer_that_equals_a_verification_word_stays():
    assert kept(CLEAN + say("my garden has an orange tree", 8.0), CHALLENGE, CLEAN + [at("garden", 8.4, 8.75), at("orange", 9.6, 9.95)]) == "my garden has an orange tree"


def test_one_word_nobody_recognised_between_two_known_ones_is_left_out_too():
    heard = [CLEAN[0], CLEAN[1], CLEAN[3]]
    words = [CLEAN[0], CLEAN[1], at("near", 5.6, 5.8), at("her", 5.82, 6.0), CLEAN[3]]
    assert kept(words + say(SHORT, 8.0), CHALLENGE, heard) == SHORT


def test_a_first_word_nobody_recognised_is_left_out_too():
    words = [at("are", 0.5, 0.7), at("range", 0.72, 0.9), *CLEAN[1:]]
    assert kept(words + say(SHORT, 8.0), CHALLENGE, CLEAN[1:]) == SHORT


def test_a_student_who_did_not_read_the_words_loses_nothing():
    assert kept(say(LONG), ["river", "castle", "window", "pillow"], []) == LONG                                        # "river" is part of the answer
    assert kept(say("the river near my house"), ["river", "castle", "window", "pillow"], [at("river", 0.4, 0.75)]) == "the river near my house"
    # invented hits of the closed vocabulary far inside the answer are not a reading of the words
    assert kept(say(LONG), ["forest", "meadow", "window", "pillow"], [at("forest", 6.0, 6.35), at("meadow", 9.2, 9.55)]) == LONG


def test_all_four_words_in_order_are_found_even_when_the_student_reads_them_after_the_answer():
    late = [at(w.word, w.start + 20, w.end + 20) for w in CLEAN]
    assert kept(say(SHORT) + late, CHALLENGE, late) == SHORT


def test_low_confidence_hits_do_not_count():
    assert kept(say(SHORT), CHALLENGE, [at("orange", 0.0, 0.35, 0.2), at("garden", 0.4, 0.75, 0.3)]) == SHORT


# ------------------------------------------------------------------------------------------------ the whole pipeline: what the grader really receives
class Grader:
    """Stands in for Ollama: records the complete prompts and answers with a valid rubric."""

    def __init__(self):
        self.prompts = []

    async def generate_structured(self, *, system_prompt, user_prompt, response_model, user_id=None, options=None):
        self.prompts.append((system_prompt, user_prompt))
        rubric = [{"category": c, "score": m * 0.7, "max_score": m, "feedback": "ok"} for c, m in (("content", 40), ("grammar", 25), ("vocabulary", 20), ("fluency", 15))]
        return SpeakingEvaluationModelOutput(rubric_breakdown=rubric, overall_feedback="ok", grammar_notes=[], vocabulary_notes=[], fluency_notes=[], corrected_version="x", strengths=[], suggestions=[])


async def run(words, heard, challenge, *, grammar_fails=False):
    sub = SpeakingSubmission(id=uuid.uuid4(), user_id=uuid.uuid4(), topic="My weekend", audio_file_path="speaking/u/s/original.webm", status=SpeakingSubmissionStatus.PROCESSING, submitted_at=datetime.now(UTC))
    db = MagicMock(commit=AsyncMock(), rollback=AsyncMock(), get=AsyncMock(return_value=sub), scalar=AsyncMock(return_value=SpeakingSubmissionStatus.PROCESSING))
    db.execute = AsyncMock(return_value=MagicMock(first=MagicMock(return_value=(challenge,) if challenge else None)))
    grader, full = Grader(), TranscriptResult(" ".join(w.word for w in words), words)
    closed = AsyncMock(side_effect=RuntimeError("no model")) if grammar_fails else AsyncMock(return_value=TranscriptResult("", heard))
    p = "app.services.speaking.pipeline."
    with patch(p + "storage_service") as store, patch(p + "normalize_to_wav", AsyncMock(return_value=b"wav")), patch(p + "validate_normalized_audio"), patch(p + "wav_duration_seconds", return_value=12.0), \
         patch(p + "transcribe", AsyncMock(return_value=full)), patch.object(si, "transcribe", closed), patch(p + "get_ollama_chat_provider", return_value=grader), patch(p + "touch_lease", AsyncMock()), \
         patch(p + "check_and_increment_ai_quota", AsyncMock(return_value="q")) as quota, patch(p + "refund_ai_quota", AsyncMock(return_value=True)), \
         patch(p + "evaluate_speaking", evaluate_speaking), patch.object(get_settings(), "capture_v2_enabled", True):
        store.read_bytes.return_value = b"original audio"
        await process_speaking_submission(db, submission_id=sub.id)
        writes = [c for c in store.method_calls if c[0] != "read_bytes"]
    return sub, grader, full, quota, writes


@pytest.mark.parametrize("answer", [SHORT, LONG])
async def test_the_prompt_is_identical_with_and_without_the_verification_words(answer):
    """The proof that the score cannot depend on the words: the model receives byte-for-byte the same prompts as for a recording without them."""
    with_words, g1, full, _, writes = await run(CLEAN + say(answer, 8.0), CLEAN, CHALLENGE)
    without, g2, _, _, _ = await run(say(answer), [], None)
    assert g1.prompts == g2.prompts and len(g1.prompts) == 1 and answer in g1.prompts[0][0]
    assert not any(w in g1.prompts[0][0] for w in ("orange", "mirror", "pepper"))
    assert with_words.transcript_text == full.text == f"orange garden mirror pepper {answer}" and len(with_words.transcript_words) == len(full.words)      # the stored transcript is complete
    assert writes == []                                                                                                                                  # the audio file is only read
    assert with_words.evaluation["scoring_input"] == {"excluded_words": CHALLENGE, "reason": "capture_verification_words"}
    assert {k: v for k, v in with_words.evaluation.items() if k != "scoring_input"} == without.evaluation and "scoring_input" not in without.evaluation


async def test_only_the_verification_words_is_not_an_answer_no_score_no_quota():
    sub, grader, full, quota, _ = await run(CLEAN, CLEAN, CHALLENGE)
    assert sub.status == SpeakingSubmissionStatus.FAILED and sub.processing_error.startswith("Nội dung ghi âm quá ngắn") and sub.evaluation is None
    assert sub.transcript_text == full.text and grader.prompts == []
    quota.assert_not_awaited()


async def test_the_low_confidence_hint_does_not_name_a_verification_word():
    words = [at("lamb", 0.5, 0.9, 0.2), CLEAN[1], CLEAN[2], CLEAN[3]] + say(SHORT, 8.0)
    _, grader, _, _, _ = await run(words, CLEAN, CHALLENGE)
    assert "lamb" not in grader.prompts[0][0]


async def test_when_the_second_pass_fails_exactly_recognised_words_are_still_left_out():
    _, grader, _, _, _ = await run(CLEAN + say(SHORT, 8.0), [], CHALLENGE, grammar_fails=True)
    assert "TRANSCRIPT CỦA HỌC VIÊN:\n" + SHORT in grader.prompts[0][0]


def test_a_rescore_reads_the_same_answer_and_an_old_submission_is_read_as_before():
    words = [{"word": w.word, "start": w.start, "end": w.end, "confidence": w.confidence} for w in CLEAN + say(SHORT, 8.0)]
    actor = SimpleNamespace(id=uuid.uuid4(), role=SimpleNamespace(value="teacher"))
    sub = SimpleNamespace(id=uuid.uuid4(), topic="t", transcript_text=" ".join(w["word"] for w in words), transcript_words=words, evaluation={"scoring_input": {"excluded_words": CHALLENGE}})
    with patch("app.services.speaking.ai_scoring_service.audience_for", return_value=None):
        assert request_for(RunKind.TEACHER_RESCORE, actor=actor, owner_id="x", submission=sub, option_id=None).transcript_text == SHORT
        old = json.loads(json.dumps(sub.evaluation)) and SimpleNamespace(**{**vars(sub), "evaluation": {"overall_score": 70}})
        assert request_for(RunKind.TEACHER_RESCORE, actor=actor, owner_id="x", submission=old, option_id=None).transcript_text == sub.transcript_text
