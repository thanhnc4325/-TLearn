"""exact_match_v2 wiring with fakes (no DB, no Redis, no network, no model): finalizer, evaluation model, execution service, BOTH pipeline paths, API schema, backward compatibility.

Flow checked: Vosk transcript -> Exact Word Matching (backend) -> AI rubric (original 40/25/20/15 scores) -> plausibility guard on the rubric as returned -> backend aggregation -> persisted result."""
import asyncio
import hashlib
import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pydantic import ValidationError

from app.models.enums import SpeakingSubmissionStatus, UserRole
from app.models.speaking import SpeakingSubmission
from app.models.speaking_content import SpeakingReferenceSentence
from app.models.user import User
from app.schemas.speaking import SpeakingEvaluationOut
from app.services.speaking import scoring_finalizer as fin
from app.services.speaking.pipeline import process_speaking_submission
from app.services.speaking.scoring_execution import RunKind, ScoringExecutionService
from app.services.speaking.speaking_evaluation_service import (
    PROMPT_PROFILE_V2,
    SYSTEM_PROMPT_TEMPLATE,
    SYSTEM_PROMPT_TEMPLATE_V2,
    SpeakingEvaluation,
)
from app.services.speaking.vosk_transcription_service import TranscriptResult, TranscriptWord
from tests.unit.test_scoring_execution import BASE, CAND, Options, Quota, Store, make_eval, req
from tests.unit.test_speaking_pipeline_selectable import _sub

REF = "You may call me by my first name."
HYP = "you make call me by my foot lame"
VOSK = TranscriptResult(text=HYP, words=[TranscriptWord(word=w, start=0.1 * i, end=0.1 * i + 0.08, confidence=0.9) for i, w in enumerate(HYP.split())])


def _flag(on: bool):
    return patch("app.services.speaking.scoring_finalizer.scoring_enabled", return_value=on)


# ===================================================================================== finalizer + evaluation model
def test_finalize_builds_the_authoritative_total_and_keeps_the_original_rubric_scores() -> None:
    ev = make_eval(40, 25, 20, 15)
    out = fin.finalize_evaluation(ev, reference_text=REF, transcript_text=HYP)
    assert out.overall_score == 81.25 and out.max_score == 100
    assert [(i.category, i.score, i.max_score) for i in out.rubric_breakdown] == [("content", 40, 40), ("grammar", 25, 25), ("vocabulary", 20, 20), ("fluency", 15, 15)]   # contract unchanged
    assert out.scoring.word_match.score == 31.25 and out.scoring.rubric.score == 50.0 and out.scoring.final_score == 81.25
    assert ev.overall_score == 100                                                                                                    # the input is never mutated


def test_the_total_is_always_backend_computed_a_model_total_cannot_win() -> None:
    ev = make_eval(30, 20, 15, 12)                                       # rubric sum 77 (the old total)
    out = fin.finalize_evaluation(ev, reference_text="a b c d", transcript_text="a b c d")
    assert out.overall_score == pytest.approx(50 + (30 / 40 + 20 / 25 + 15 / 20 + 12 / 15) * 12.5) and out.overall_score != 77
    with pytest.raises(ValidationError):                                  # a tampered payload whose total disagrees with its own breakdown is refused by the model
        SpeakingEvaluation(**{**out.model_dump(), "overall_score": 99.0})
    with pytest.raises(ValidationError):                                  # and so is one whose raw rubric scores were edited
        d = out.model_dump()
        d["rubric_breakdown"][0]["score"] = 1.0
        SpeakingEvaluation(**d)


def test_no_reference_keeps_the_previous_scoring_unchanged() -> None:
    ev = make_eval(30, 20, 15, 12)
    for ref in (None, ""):
        assert fin.finalize_evaluation(ev, reference_text=ref, transcript_text="anything") is ev
    assert ev.overall_score == 77 and ev.scoring is None


def test_old_payloads_are_byte_identical_and_parse_and_new_ones_carry_the_breakdown() -> None:
    old = make_eval(30, 20, 15, 12)
    payload = fin.evaluation_payload(old)
    assert "scoring" not in payload                                       # a legacy-scored result gains NO new key
    assert SpeakingEvaluation.model_validate(payload).overall_score == 77
    assert SpeakingEvaluationOut(**payload).scoring is None               # the API tolerates a stored evaluation from before this feature
    new = fin.finalize_evaluation(old, reference_text=REF, transcript_text=HYP)
    p2 = fin.evaluation_payload(new)
    assert p2["scoring"]["version"] == "exact_match_v2" and p2["overall_score"] == p2["scoring"]["final_score"]
    out = SpeakingEvaluationOut(**p2)
    assert out.scoring.word_match.matched_words == 5 and out.scoring.word_match.reference_word_count == 8
    wire = json.loads(out.model_dump_json(by_alias=True))
    assert set(wire["scoring"]) == {"version", "basis", "finalScore", "maxScore", "wordMatch", "rubric"}
    assert wire["scoring"]["wordMatch"]["matchedWords"] == 5 and wire["scoring"]["basis"] == "recognised_text"


# ===================================================================================== prompt contract is untouched; v2 is a separate profile
def test_the_frozen_production_prompt_is_not_modified_and_v2_is_a_separate_profile() -> None:
    assert hashlib.sha256(SYSTEM_PROMPT_TEMPLATE.encode()).hexdigest() == "5d18adb09ecfff7a73bc8e7ba07de8c6501232d9aa7f02380a7891d2c31e27a7"      # == production_long, pinned by the contract tests
    assert SYSTEM_PROMPT_TEMPLATE_V2 != SYSTEM_PROMPT_TEMPLATE and PROMPT_PROFILE_V2 == "speaking_eval_v2_exact_match"
    v2 = SYSTEM_PROMPT_TEMPLATE_V2
    for must in ("KHÔNG yêu cầu transcript", "KHÔNG tự sửa transcript", "KHÔNG tự nâng điểm", "KHÔNG hạ cả bốn tiêu chí về 0", "không bịa", "Không cần trả tổng điểm", "{reference_block}"):
        assert must.lower() in v2.lower(), must
    from app.services.speaking.ai_scoring_service import prompt_identity, prompt_identity_v2
    assert prompt_identity()["profile"] == "speaking_eval_v1_template"
    i2 = prompt_identity_v2()
    assert i2["profile"] == PROMPT_PROFILE_V2 and i2["prompt_hash"] != prompt_identity()["prompt_hash"] and i2["schema_hash"] == prompt_identity()["schema_hash"]


def test_evaluate_speaking_uses_the_requested_profile_and_defaults_to_production() -> None:
    from app.services.speaking.speaking_evaluation_service import SpeakingEvaluationModelOutput, evaluate_speaking
    out = make_eval()
    model_out = SpeakingEvaluationModelOutput(rubric_breakdown=out.rubric_breakdown, overall_feedback="ok", grammar_notes=[], vocabulary_notes=[], fluency_notes=[], corrected_version="x", strengths=[], suggestions=[])
    seen = []

    class Provider:
        async def generate_structured(self, *, system_prompt, user_prompt, response_model, user_id):
            seen.append(system_prompt)
            return model_out

    asyncio.run(evaluate_speaking(topic="T", transcript_text=HYP, low_confidence_words=[], user_id="u", chat_provider=Provider(), charge_quota=False))
    asyncio.run(evaluate_speaking(topic="T", transcript_text=HYP, low_confidence_words=[], user_id="u", chat_provider=Provider(), charge_quota=False, prompt_profile=PROMPT_PROFILE_V2, reference_text=REF))
    assert "THANG ĐIỂM BẮT BUỘC (tổng 100 điểm" in seen[0] and REF not in seen[0]                       # production prompt: exactly as before
    assert "CÂU THAM CHIẾU CỦA BÀI TẬP" in seen[1] and REF in seen[1] and "KHÔNG yêu cầu transcript" in seen[1]
    with pytest.raises(ValueError):
        asyncio.run(evaluate_speaking(topic="T", transcript_text=HYP, low_confidence_words=[], user_id="u", chat_provider=Provider(), prompt_profile="nope"))


# ===================================================================================== execution service (the model-selected path and the teacher re-score)
def _service(scorer, finalize=fin.finalize_evaluation):
    ids = iter(f"corr-{i}" for i in range(50))
    q, s = Quota(), Store()
    from tests.unit.test_scoring_execution import Factory, _Clock
    svc = ScoringExecutionService(options=Options([BASE, CAND]), factory=Factory(), quota=q, store=s, scorer=scorer, new_id=lambda: next(ids), clock=_Clock(),
                                  finalize=(lambda ev, r: finalize(ev, reference_text=r.reference_text, transcript_text=r.transcript_text)) if finalize else None)
    return svc, q, s


def test_execution_service_applies_the_final_score_only_for_the_v2_profile_and_after_plausibility() -> None:
    calls = []

    async def scorer(**kw):
        calls.append(kw)
        return make_eval(40, 25, 20, 15)

    svc, q, s = _service(scorer)
    base = req(RunKind.ORIGINAL, quota_uid="stu")
    r = asyncio.run(svc.execute(replace(base, transcript_text=HYP, reference_text=REF, scoring_profile=PROMPT_PROFILE_V2)))
    assert r.evaluation.overall_score == 81.25 and r.evaluation.scoring.word_match.matched_words == 5
    assert calls[0]["prompt_profile"] == PROMPT_PROFILE_V2 and calls[0]["reference_text"] == REF and calls[0]["charge_quota"] is False
    assert s.completed[0][2].overall_score == 81.25                      # the run record stores the SAME final evaluation the student sees
    # the production profile is exactly today's behaviour: no extra scorer arguments, no finalize
    r2 = asyncio.run(svc.execute(replace(base, transcript_text=HYP)))
    assert r2.evaluation.overall_score == 100 and r2.evaluation.scoring is None and "prompt_profile" not in calls[1]


def test_an_implausible_rubric_is_still_rejected_before_any_final_score_is_built() -> None:
    from app.services.speaking.scoring_execution import ExecutionFailed

    async def bad_scorer(**kw):
        return make_eval(3.5, 2.5, 3.5, 2.5)                             # the "invented small scale" signature on a long transcript

    svc, q, s = _service(bad_scorer)
    long_hyp = " ".join(["word"] * 40)
    with pytest.raises(ExecutionFailed):
        asyncio.run(svc.execute(replace(req(RunKind.ORIGINAL), transcript_text=long_hyp, low_confidence_words=[], reference_text="word " * 40, scoring_profile=PROMPT_PROFILE_V2)))
    assert s.failed and s.completed == [] and q.refunded                   # failed run, quota returned, no grade stored


# ===================================================================================== pipelines
def _db(sub, role, reference=None):
    db = MagicMock()
    owner = SimpleNamespace(id=sub.user_id, role=role)
    db.get = AsyncMock(side_effect=lambda model, pk: sub if model is SpeakingSubmission else owner if model is User else reference if model is SpeakingReferenceSentence else None)
    db.commit, db.rollback = AsyncMock(), AsyncMock()
    return db


def _patches(evaluate):
    return (patch("app.services.speaking.pipeline.storage_service.read_bytes", return_value=b"raw"), patch("app.services.speaking.pipeline.normalize_to_wav", AsyncMock(return_value=b"wav")),
            patch("app.services.speaking.pipeline.validate_normalized_audio", MagicMock(return_value=None)), patch("app.services.speaking.pipeline.wav_duration_seconds", return_value=2.0),
            patch("app.services.speaking.pipeline.transcribe", AsyncMock(return_value=VOSK)), patch("app.services.speaking.pipeline.evaluate_speaking", evaluate),
            patch("app.services.speaking.pipeline.check_and_increment_ai_quota", AsyncMock(return_value="k")), patch("app.services.speaking.pipeline.refund_ai_quota", AsyncMock(return_value=True)))


def _legacy(sub, db, evaluate):
    ps = _patches(evaluate)
    for p in ps:
        p.start()
    try:
        asyncio.run(process_speaking_submission(db, submission_id=sub.id))
    finally:
        for p in reversed(ps):
            p.stop()


def _with_reference():
    sub = _sub()
    sub.reference_sentence_id = __import__("uuid").uuid4()
    return sub, _db(sub, UserRole.STUDENT, SimpleNamespace(sentence_text=REF))


def test_legacy_pipeline_stores_the_final_score_and_the_breakdown_when_enabled_with_a_reference() -> None:
    sub, db = _with_reference()
    evaluate = AsyncMock(return_value=make_eval(40, 25, 20, 15))
    with _flag(True):
        _legacy(sub, db, evaluate)
    assert sub.status == SpeakingSubmissionStatus.COMPLETED
    assert sub.evaluation["overall_score"] == 81.25 and sub.evaluation["max_score"] == 100
    sc = sub.evaluation["scoring"]
    assert sc["word_match"]["matched_words"] == 5 and sc["word_match"]["reference_word_count"] == 8 and sc["word_match"]["score"] == 31.25
    assert sc["rubric"]["score"] == 50.0 and sc["final_score"] == 81.25 and sc["version"] == "exact_match_v2"
    assert [i["raw_score"] for i in sc["rubric"]["items"]] == [40, 25, 20, 15]
    kw = evaluate.await_args.kwargs
    assert kw["prompt_profile"] == PROMPT_PROFILE_V2 and kw["reference_text"] == REF and kw["charge_quota"] is False
    assert sub.transcript_text == HYP                                      # the transcript is stored as Vosk produced it (never edited)


def test_legacy_pipeline_is_exactly_the_old_behaviour_when_the_flag_is_off_or_there_is_no_reference() -> None:
    for flag, with_ref in ((False, True), (True, False)):
        sub = _sub()
        if with_ref:
            sub.reference_sentence_id = __import__("uuid").uuid4()
        db = _db(sub, UserRole.STUDENT, SimpleNamespace(sentence_text=REF))
        evaluate = AsyncMock(return_value=make_eval(30, 20, 15, 12))
        with _flag(flag):
            _legacy(sub, db, evaluate)
        assert sub.status == SpeakingSubmissionStatus.COMPLETED
        assert sub.evaluation["overall_score"] == 77 and "scoring" not in sub.evaluation
        assert "prompt_profile" not in evaluate.await_args.kwargs and "reference_text" not in evaluate.await_args.kwargs


def test_selectable_pipeline_passes_the_reference_to_the_shared_execution_path() -> None:
    sub, db = _with_reference()
    seen = {}

    class Svc:
        async def execute(self, request):
            seen["req"] = request
            ev = fin.finalize_evaluation(make_eval(40, 25, 20, 15), reference_text=request.reference_text, transcript_text=request.transcript_text)
            return SimpleNamespace(evaluation=ev)

    ps = _patches(AsyncMock())
    for p in ps:
        p.start()
    try:
        with _flag(True), patch("app.services.speaking.ai_scoring_service.build_execution_service", return_value=Svc()):
            asyncio.run(process_speaking_submission(db, submission_id=sub.id, model_option_id="speaking-8b", run_kind="original"))
    finally:
        for p in reversed(ps):
            p.stop()
    assert seen["req"].reference_text == REF and seen["req"].scoring_profile == PROMPT_PROFILE_V2
    assert sub.status == SpeakingSubmissionStatus.COMPLETED and sub.evaluation["overall_score"] == 81.25 and sub.evaluation["scoring"]["word_match"]["matched_words"] == 5


def test_rescore_request_carries_the_reference_only_when_scoring_applies() -> None:
    from app.services.speaking.ai_scoring_service import request_for
    sub = _sub()
    sub.transcript_text, sub.transcript_words = HYP, []
    actor = SimpleNamespace(id=sub.user_id, role=UserRole.STUDENT)
    with_ref = request_for(RunKind.ORIGINAL, actor=actor, owner_id=str(sub.user_id), submission=sub, option_id=None, reference_text=REF)
    without = request_for(RunKind.ORIGINAL, actor=actor, owner_id=str(sub.user_id), submission=sub, option_id=None)
    assert (with_ref.reference_text, with_ref.scoring_profile) == (REF, PROMPT_PROFILE_V2)
    assert (without.reference_text, without.scoring_profile) == (None, "production")


def test_reference_text_for_requires_the_flag_a_reference_id_and_a_word() -> None:
    sub = _sub()
    db = _db(sub, UserRole.STUDENT, SimpleNamespace(sentence_text=REF))
    with _flag(True):
        assert asyncio.run(fin.reference_text_for(db, sub)) is None       # no reference id (free topic)
        sub.reference_sentence_id = __import__("uuid").uuid4()
        assert asyncio.run(fin.reference_text_for(db, sub)) == REF
        db2 = _db(sub, UserRole.STUDENT, SimpleNamespace(sentence_text=" ... "))
        assert asyncio.run(fin.reference_text_for(db2, sub)) is None      # a reference without any word cannot be matched
    with _flag(False):
        assert asyncio.run(fin.reference_text_for(db, sub)) is None       # flag off: the previous scoring everywhere


# ===================================================================================== scoring version visibility (final integration round)
def test_scoring_version_is_derived_from_the_stored_json_and_never_rewritten() -> None:
    from app.services.speaking.exact_scoring import LEGACY_VERSION, SCORING_VERSION, camelize, scoring_version_of
    legacy = fin.evaluation_payload(make_eval(30, 20, 15, 12))
    v2 = fin.evaluation_payload(fin.finalize_evaluation(make_eval(40, 25, 20, 15), reference_text=REF, transcript_text=HYP))
    assert scoring_version_of(legacy) == LEGACY_VERSION == "legacy" and scoring_version_of(v2) == SCORING_VERSION == "exact_match_v2"
    assert scoring_version_of(None) == "legacy" and scoring_version_of({"scoring": None}) == "legacy" and scoring_version_of({}) == "legacy"
    assert "scoring_version" not in legacy and "scoring_version" not in v2            # derived on read: the stored JSON gains no key
    out = SpeakingEvaluationOut(**legacy)
    assert out.scoring_version == "legacy" and out.scoring is None
    assert SpeakingEvaluationOut(**v2).scoring_version == "exact_match_v2"
    wire = json.loads(SpeakingEvaluationOut(**v2).model_dump_json(by_alias=True))
    assert wire["scoringVersion"] == "exact_match_v2"
    cam = camelize(v2["scoring"])
    assert cam["wordMatch"]["matchedWords"] == 5 and cam["rubric"]["items"][0]["contributionMax"] == 12.5 and "word_match" not in cam


def test_the_student_view_of_a_teacher_rescore_carries_the_breakdown_and_the_version() -> None:
    from app.services.speaking.ai_scoring_service import student_view_of_run
    ev = fin.evaluation_payload(fin.finalize_evaluation(make_eval(40, 25, 20, 15), reference_text=REF, transcript_text=HYP))
    v = student_view_of_run(SimpleNamespace(completed_at=None, evaluation=ev))
    assert v["scoringVersion"] == "exact_match_v2" and v["scoring"]["wordMatch"]["matchedWords"] == 5 and v["scoring"]["finalScore"] == 81.25 and v["isOfficialGrade"] is False
    old = student_view_of_run(SimpleNamespace(completed_at=None, evaluation=fin.evaluation_payload(make_eval(30, 20, 15, 12))))
    assert old["scoringVersion"] == "legacy" and old["scoring"] is None and old["overallScore"] == 77
