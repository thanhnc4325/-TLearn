"""Round 9: malformed-rubric handling, the ONE bounded retry, quota/idempotency. Real OllamaChatProvider + real evaluate_speaking; only the HTTP client is scripted (no model, no network)."""
import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from app.models.enums import AiModelOrigin, AiModelStatus
from app.services.ai.model_selection import Audience, OptionFacts
from app.services.ai.ollama_chat_provider import OllamaChatError, OllamaChatProvider, OllamaSchemaError
from app.services.speaking import speaking_evaluation_service as svc
from app.services.speaking.scoring_execution import ExecutionFailed, ExecutionRequest, RunConflict, RunHandle, RunKind, ScoringExecutionService
from app.services.speaking.user_errors import GENERIC_PROCESSING_ERROR, MALFORMED_AI_ERROR, user_safe_processing_error

TRANSCRIPT = "I like rice and fish. My mother cooks it very well every day."


def good(**over):
    d = {"rubric_breakdown": [{"category": c, "score": s, "max_score": m, "feedback": "ok"} for c, s, m in (("content", 30, 40), ("grammar", 20, 25), ("vocabulary", 15, 20), ("fluency", 10, 15))],
         "overall_feedback": "ok", "grammar_notes": [], "vocabulary_notes": [], "fluency_notes": [], "corrected_version": "x", "strengths": [], "suggestions": []}
    d.update(over)
    return d


def rubric(*items):
    return good(rubric_breakdown=[{"category": c, "score": s, "max_score": m, "feedback": "f"} for c, s, m in items])


FULL = (("content", 30, 40), ("grammar", 20, 25), ("vocabulary", 15, 20), ("fluency", 10, 15))
MALFORMED = {
    "duplicate_category": json.dumps(rubric(*FULL, ("grammar", 20, 25))),
    "missing_category": json.dumps(rubric(*FULL[:3])),
    "unknown_category": json.dumps(rubric(*FULL[:3], ("pronunciation", 10, 15))),
    "score_above_max": json.dumps(rubric(("content", 41, 40), *FULL[1:])),
    "negative_score": json.dumps(rubric(("content", -1, 40), *FULL[1:])),
    "wrong_max_score": json.dumps(rubric(("content", 30, 50), *FULL[1:])),
    "wrong_type": json.dumps(good(strengths="not a list")),
    "missing_field": json.dumps({k: v for k, v in good().items() if k != "corrected_version"}),
    "malformed_json": '{"rubric_breakdown": [ {"category": "content", ',
    "extra_prose": "Sure! Here is the grading:\n" + json.dumps(good()),
    "not_json": "I cannot grade this.",
}


class Resp:
    def __init__(self, content, done_reason="stop", status=200):
        self.status_code, self._b = status, {"message": {"role": "assistant", "content": content}, "done_reason": done_reason}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError("bad", request=MagicMock(), response=self)

    def json(self):
        return self._b


class Scripted:
    """a fake httpx.AsyncClient whose successive posts follow `script` (a Resp or an exception)"""
    def __init__(self, script):
        self.script, self.payloads = list(script), []
        self.client = MagicMock()
        self.client.__aenter__ = AsyncMock(return_value=self.client)
        self.client.__aexit__ = AsyncMock(return_value=False)

        async def post(url, json=None, **kw):  # noqa: A002
            self.payloads.append(json)
            nxt = self.script.pop(0)
            if isinstance(nxt, BaseException):
                raise nxt
            return nxt
        self.client.post = post

    def patch(self):
        return patch("app.services.ai.ollama_chat_provider.httpx.AsyncClient", return_value=self.client)


def provider():
    return OllamaChatProvider(base_url="http://x:11434", model="qwen3:8b", timeout=5.0)


async def run_eval(script, **kw):
    s = Scripted(script)
    with s.patch():
        try:
            return s, await svc.evaluate_speaking(topic="Food", transcript_text=TRANSCRIPT, low_confidence_words=[], user_id="u1", chat_provider=provider(), charge_quota=False, **kw), None
        except Exception as exc:  # noqa: BLE001
            return s, None, exc


# ---------------------------------------------------------------- parsing / validation
async def test_valid_output_needs_no_retry_and_total_is_the_rubric_sum():
    s, ev, err = await run_eval([Resp(json.dumps(good()))])
    assert err is None and len(s.payloads) == 1 and ev.overall_score == 75.0 and ev.max_score == 100


@pytest.mark.parametrize("name", sorted(MALFORMED))
async def test_each_malformed_shape_is_rejected_then_retried_exactly_once(name):
    s, ev, err = await run_eval([Resp(MALFORMED[name]), Resp(json.dumps(good()))])
    assert err is None and len(s.payloads) == 2, name                       # one retry, recovered
    assert ev.overall_score == 75.0
    assert "THÔNG BÁO HỆ THỐNG" in s.payloads[1]["messages"][1]["content"] and "THÔNG BÁO HỆ THỐNG" not in s.payloads[0]["messages"][1]["content"]
    assert s.payloads[0]["model"] == s.payloads[1]["model"] == "qwen3:8b"     # the SAME model; nothing else changed
    assert s.payloads[0]["messages"][0] == s.payloads[1]["messages"][0] and s.payloads[0]["format"] == s.payloads[1]["format"]


@pytest.mark.parametrize("name", sorted(MALFORMED))
async def test_a_second_malformed_answer_fails_and_there_is_never_a_third_call(name):
    s, ev, err = await run_eval([Resp(MALFORMED[name]), Resp(MALFORMED[name]), Resp(json.dumps(good()))])
    assert ev is None and isinstance(err, OllamaSchemaError) and len(s.payloads) == 2 and len(s.script) == 1


async def test_duplicate_category_is_named_and_never_silently_deduplicated():
    s, ev, err = await run_eval([Resp(MALFORMED["duplicate_category"]), Resp(MALFORMED["duplicate_category"])])
    assert isinstance(err, OllamaSchemaError) and err.kind == "schema" and "grammar" in " ".join(err.problems) and ev is None


async def test_truncated_output_is_classified_and_retried():
    s, ev, err = await run_eval([Resp('{"rubric_breakdown": [{"category": "content", "sco', done_reason="length"), Resp(json.dumps(good()))])
    assert err is None and len(s.payloads) == 2
    s2, _, err2 = await run_eval([Resp('{"rubric_breakdown": [{"cat', done_reason="length")] * 2)
    assert isinstance(err2, OllamaSchemaError) and err2.kind == "truncated"


async def test_error_kinds():
    for name, kind in (("malformed_json", "invalid_json"), ("not_json", "invalid_json"), ("extra_prose", "invalid_json"), ("duplicate_category", "schema"), ("score_above_max", "schema")):
        _, _, err = await run_eval([Resp(MALFORMED[name])] * 2)
        assert err.kind == kind, name


# ---------------------------------------------------------------- failures that must NOT be retried
@pytest.mark.parametrize("first", [httpx.ReadTimeout("t"), httpx.ConnectError("c"), Resp("", status=500), Resp("")], ids=["timeout", "connect", "http500", "empty"])
async def test_infrastructure_or_empty_failures_are_never_retried(first):
    s, ev, err = await run_eval([first, Resp(json.dumps(good()))])
    assert ev is None and isinstance(err, OllamaChatError) and not isinstance(err, OllamaSchemaError) and len(s.payloads) == 1


async def test_invalid_prompt_profile_fails_before_any_call_and_charge():
    with pytest.raises(ValueError):
        await svc.evaluate_speaking(topic="t", transcript_text="x", low_confidence_words=[], user_id="u", chat_provider=provider(), charge_quota=True, prompt_profile="nope")


# ---------------------------------------------------------------- student-visible message
def test_student_message_distinguishes_malformed_from_unavailable():
    cause = OllamaSchemaError("m", kind="schema", problems=[], raw_length=1)
    wrapped = ExecutionFailed("x", run_id="r", correlation_id="c", quota_refunded=True)
    wrapped.__cause__ = cause
    assert user_safe_processing_error(cause) == MALFORMED_AI_ERROR and user_safe_processing_error(wrapped) == MALFORMED_AI_ERROR
    assert user_safe_processing_error(OllamaChatError("Could not connect to http://host:11434")) == GENERIC_PROCESSING_ERROR
    assert "http" not in MALFORMED_AI_ERROR and "Ollama" not in MALFORMED_AI_ERROR


# ---------------------------------------------------------------- quota / idempotency through the real execution service
DIG = "a" * 64
BASE = OptionFacts("speaking-8b", "Qwen3:8B", "ver-base", AiModelStatus.ACTIVE, AiModelOrigin.EXTERNAL_PULL, True, True, True, True, True, DIG, DIG, True,
                   model_key="qwen3-8b", version_label="v1", artifact_ref="qwen3:8b", config_sha256="1" * 64)


class Options:
    async def load(self):
        return [BASE]


class Quota:
    def __init__(self):
        self.charged, self.refunded = [], []

    async def charge(self, uid):
        self.charged.append(uid)
        return f"res-{len(self.charged)}"

    async def refund(self, res):
        if res in self.refunded:
            return False
        self.refunded.append(res)
        return True


class Factory:
    def __init__(self, prov):
        self.prov = prov

    def for_option(self, facts, audience):
        return self.prov


class Store:
    def __init__(self, conflict_on=None):
        self.created, self.completed, self.failed, self.conflict_on = [], [], [], conflict_on

    async def create(self, req, chosen, cid, quota_charged):
        if self.conflict_on is not None and len(self.created) + 1 == self.conflict_on:
            raise RunConflict("live run")
        self.created.append(cid)
        return RunHandle(f"run-{len(self.created)}", cid)

    async def complete(self, run, *, req, identity, evaluation, latency_ms):
        self.completed.append((run.run_id, evaluation.overall_score))

    async def fail(self, run, *, error, quota_refunded):
        self.failed.append((run.run_id, error, quota_refunded))


def exec_service(script, store=None):
    s = Scripted(script)
    q, st = Quota(), store or Store()
    ids = iter(f"c{i}" for i in range(50))
    es = ScoringExecutionService(options=Options(), factory=Factory(provider()), quota=q, store=st, scorer=svc.evaluate_speaking, new_id=lambda: next(ids))
    return s, es, q, st


def request():
    return ExecutionRequest(RunKind.ORIGINAL, Audience.STUDENT, "stu", "sub-1", "stu", "Food", TRANSCRIPT, [], None, "stu")


async def test_retry_that_recovers_charges_one_unit_makes_one_run_and_refunds_nothing():
    s, es, q, st = exec_service([Resp(MALFORMED["duplicate_category"]), Resp(json.dumps(good()))])
    with s.patch():
        res = await es.execute(request())
    assert len(s.payloads) == 2 and q.charged == ["stu"] and q.refunded == [] and len(st.created) == 1 and len(st.completed) == 1 and st.failed == [] and res.evaluation.overall_score == 75.0


async def test_retry_that_fails_refunds_exactly_once_and_records_one_failed_run():
    s, es, q, st = exec_service([Resp(MALFORMED["duplicate_category"])] * 2)
    with s.patch(), pytest.raises(ExecutionFailed) as e:
        await es.execute(request())
    assert isinstance(e.value.__cause__, OllamaSchemaError) and len(s.payloads) == 2
    assert q.charged == ["stu"] and q.refunded == ["res-1"] and len(st.created) == 1 and st.completed == [] and len(st.failed) == 1 and st.failed[0][2] is True


async def test_worker_crash_between_first_answer_and_retry_refunds_once_and_leaves_one_failed_run():
    s, es, q, st = exec_service([Resp(MALFORMED["duplicate_category"]), asyncio.CancelledError()])
    with s.patch(), pytest.raises(asyncio.CancelledError):
        await es.execute(request())
    assert len(s.payloads) == 2 and q.charged == ["stu"] and q.refunded == ["res-1"] and st.completed == [] and len(st.failed) == 1


async def test_duplicate_submission_second_run_conflicts_is_refunded_and_first_result_is_not_overwritten():
    st = Store(conflict_on=2)
    s, es, q, _ = exec_service([Resp(json.dumps(good()))], store=st)
    with s.patch():
        first = await es.execute(request())
        with pytest.raises(RunConflict):
            await es.execute(request())
    assert len(st.completed) == 1 and first.evaluation.overall_score == 75.0 and len(q.charged) == 2 and q.refunded == ["res-2"]


# ---------------------------------------------------------------- Round 10: append-only attempt audit (content-free)
class RecordingStore(Store):
    def __init__(self, **kw):
        super().__init__(**kw)
        self.attempts: dict[str, list[dict]] = {}

    async def record_attempts(self, run, attempts):
        self.attempts[run.run_id] = [dict(a) for a in attempts]


async def test_audit_clean_first_attempt_records_one_valid_attempt():
    s, es, q, st = exec_service([Resp(json.dumps(good()))], store=RecordingStore())
    with s.patch():
        await es.execute(request())
    a = st.attempts["run-1"]
    assert [(x["attempt_no"], x["kind"], x["outcome"], x["retry_reason"]) for x in a] == [(1, "initial", "valid", None)]
    assert a[0]["started_at"] <= a[0]["completed_at"]


async def test_audit_retry_that_recovers_records_both_attempts_with_reason():
    s, es, q, st = exec_service([Resp(MALFORMED["duplicate_category"]), Resp(json.dumps(good()))], store=RecordingStore())
    with s.patch():
        await es.execute(request())
    a = st.attempts["run-1"]
    assert [(x["attempt_no"], x["kind"], x["outcome"]) for x in a] == [(1, "initial", "malformed"), (2, "format_retry", "valid")]
    assert a[1]["retry_reason"] == "schema" and a[0]["failure_reason"] == "malformed:schema" and a[0]["problems"][0] == "schema"
    assert q.charged == ["stu"] and q.refunded == [] and len(st.completed) == 1   # auditing changed nothing about quota or the result


async def test_audit_retry_that_fails_records_final_reason_and_still_refunds_once():
    s, es, q, st = exec_service([Resp(MALFORMED["duplicate_category"])] * 2, store=RecordingStore())
    with s.patch(), pytest.raises(ExecutionFailed):
        await es.execute(request())
    a = st.attempts["run-1"]
    assert [x["outcome"] for x in a] == ["malformed", "malformed"] and a[1]["failure_reason"].startswith("malformed:") and len(a) == 2
    assert q.refunded == ["res-1"] and len(st.failed) == 1


async def test_audit_worker_crash_during_retry_is_recorded_as_interrupted():
    s, es, q, st = exec_service([Resp(MALFORMED["duplicate_category"]), asyncio.CancelledError()], store=RecordingStore())
    with s.patch(), pytest.raises(asyncio.CancelledError):
        await es.execute(request())
    a = st.attempts["run-1"]
    assert [(x["attempt_no"], x["outcome"]) for x in a] == [(1, "malformed"), (2, "interrupted")] and a[1]["completed_at"] is None
    assert q.refunded == ["res-1"]


async def test_audit_infrastructure_failure_is_one_failed_attempt_and_no_retry():
    s, es, q, st = exec_service([httpx.ReadTimeout("slow")], store=RecordingStore())
    with s.patch(), pytest.raises(ExecutionFailed):
        await es.execute(request())
    a = st.attempts["run-1"]
    assert len(a) == 1 and a[0]["outcome"] == "failed" and a[0]["failure_reason"] and len(s.payloads) == 1


async def test_audit_write_failure_never_changes_the_evaluation_outcome():
    class Broken(RecordingStore):
        async def record_attempts(self, run, attempts):
            raise RuntimeError("audit table unavailable")

    s, es, q, st = exec_service([Resp(MALFORMED["duplicate_category"]), Resp(json.dumps(good()))], store=Broken())
    with s.patch():
        res = await es.execute(request())
    assert res.evaluation.overall_score == 75.0 and len(st.completed) == 1 and q.refunded == []


async def test_audit_is_content_free():
    s, es, q, st = exec_service([Resp(MALFORMED["duplicate_category"]), Resp(json.dumps(good()))], store=RecordingStore())
    with s.patch():
        await es.execute(request())
    blob = json.dumps(st.attempts, default=str)
    assert TRANSCRIPT not in blob and "mother cooks" not in blob


async def test_stores_without_audit_support_still_work_unchanged():
    s, es, q, st = exec_service([Resp(json.dumps(good()))])   # plain Store has no record_attempts
    with s.patch():
        await es.execute(request())
    assert len(st.completed) == 1
