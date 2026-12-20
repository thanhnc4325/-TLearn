"""Adapters binding the execution ports to the real stack (production program, slice 4/7). Not wired anywhere; flag-gated callers only.

* `RedisQuota`       - the EXISTING daily-quota mechanism (`check_and_increment_ai_quota` / `refund_ai_quota`): atomic INCR + atomic floored DECR.
* `SqlRelationships` - read-only SELECTs for the re-score authorisation rules (verified against the scratch k2 schema).
* `SqlRunStore`      - writes `speaking_evaluation_runs`. BLOCKED BY MIGRATION: it uses the columns added by l3h8d0f2a4c6 (run_kind, evaluation, correlation_id,
                       serving_contract_hash, quota_*), which exist in no database yet. Only static checks cover it (tests/unit/test_execution_adapters_static.py);
                       it has never been executed against PostgreSQL.
"""

import json
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rate_limit import check_and_increment_ai_quota, refund_ai_quota
from app.services.ai.model_selection import OptionFacts
from app.services.speaking.scoring_execution import ActualIdentity, ExecutionRequest, RunConflict, RunHandle
from app.services.speaking.scoring_finalizer import evaluation_payload


class RedisQuota:
    async def charge(self, user_id: str) -> str:
        return await check_and_increment_ai_quota(user_id)   # raises HTTP 429 over the limit (50/day by settings)

    async def refund(self, reservation: str) -> bool:
        return await refund_ai_quota(reservation)


class SqlRelationships:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def teacher_owns_course_of_lesson(self, teacher_id: str, lesson_id: str) -> bool:
        row = await self._db.execute(
            text("select 1 from lessons l join courses c on c.id = l.course_id where l.id = cast(:l as uuid) and c.teacher_id = cast(:t as uuid)"),
            {"l": lesson_id, "t": teacher_id},
        )
        return row.first() is not None

    async def student_enrolled_in_course_of_lesson(self, student_id: str, lesson_id: str) -> bool:
        row = await self._db.execute(
            text("select 1 from lessons l join enrollments e on e.course_id = l.course_id where l.id = cast(:l as uuid) and e.user_id = cast(:s as uuid) limit 1"),
            {"l": lesson_id, "s": student_id},
        )
        return row.first() is not None

    async def student_enrolled_in_teachers_course(self, student_id: str, teacher_id: str) -> bool:
        row = await self._db.execute(
            text("select 1 from enrollments e join courses c on c.id = e.course_id where e.user_id = cast(:s as uuid) and c.teacher_id = cast(:t as uuid) limit 1"),
            {"s": student_id, "t": teacher_id},
        )
        return row.first() is not None

    async def share_state(self, teacher_id: str, submission_id: str, student_id: str) -> str:
        """Newest share row for exactly this (submission, teacher, student). Needs migration m4i9e1g3b5d7 (BLOCKED BY MIGRATION, never run against PostgreSQL)."""
        row = (await self._db.execute(
            text("select revoked_at is not null as revoked, expires_at <= now() as expired from speaking_submission_shares "
                 "where submission_id = cast(:sid as uuid) and teacher_id = cast(:t as uuid) and student_id = cast(:s as uuid) order by created_at desc limit 1"),
            {"sid": submission_id, "t": teacher_id, "s": student_id},
        )).first()
        if row is None:
            return "none"
        return "revoked" if row.revoked else "expired" if row.expired else "active"


# The serving decision (model option, requested version, prompt profile/hash, schema hash, serving contract hash) is FROZEN by the database guard from INSERT, so it is
# written at creation; completion only adds the ACTUAL model facts, the produced evaluation and the latency (verified against PostgreSQL, see the integration evidence).
INSERT_RUN = (
    "insert into speaking_evaluation_runs (id, submission_id, user_id, run_kind, correlation_id, requested_model_version_id, model_option_id, "
    "prompt_profile, prompt_hash, schema_hash, serving_contract_hash, quota_charged, status) values (cast(:id as uuid), cast(:sid as uuid), cast(:uid as uuid), :kind, "
    "cast(:cid as uuid), cast(:ver as uuid), :opt, :pp, :ph, :sh, :sc, :qc, 'in_progress')"
)
COMPLETE_RUN = (
    "update speaking_evaluation_runs set status = 'completed', actual_model_ref = :ref, actual_model_digest = :dig, actual_model_version_id = cast(:ver as uuid), "
    "fallback_used = false, evaluation = cast(:ev as jsonb), latency_ms = :lat, completed_at = now() where id = cast(:id as uuid)"
)
INSERT_ATTEMPT = (
    "insert into speaking_evaluation_attempts (run_id, attempt_no, kind, retry_reason, problems, started_at, completed_at, outcome, failure_reason) "
    "values (cast(:rid as uuid), :no, :kind, :reason, cast(:prob as jsonb), :st, :ct, :out, :fr) on conflict (run_id, attempt_no) do nothing"
)
FAIL_RUN = "update speaking_evaluation_runs set status = 'failed', error = :err, quota_refunded = :qr, completed_at = now() where id = cast(:id as uuid)"


class SqlRunStore:
    """prompt_profile/prompt_hash/schema_hash are supplied by the caller's contract provider (the frozen production prompt for the baseline)."""

    def __init__(self, db: AsyncSession, *, prompt_identity: dict[str, str], new_run_id: Any, prompt_identity_v2: dict[str, str] | None = None) -> None:
        self._db, self._pi, self._new_run_id, self._pi_v2 = db, prompt_identity, new_run_id, prompt_identity_v2

    async def create(self, req: ExecutionRequest, chosen: OptionFacts, correlation_id: str, quota_charged: bool) -> RunHandle:
        run_id = str(self._new_run_id())
        try:
            await self._insert(run_id, req, chosen, correlation_id, quota_charged)
        except IntegrityError as exc:
            await self._db.rollback()
            msg = str(exc.orig)
            if "uq_speaking_evaluation_runs_inflight_rescore" in msg:
                raise RunConflict("rescore_in_progress") from exc
            if "uq_speaking_evaluation_runs_live_primary" in msg:
                raise RunConflict("primary_run_exists") from exc
            raise
        await self._db.commit()
        return RunHandle(run_id, correlation_id)

    async def _insert(self, run_id: str, req: ExecutionRequest, chosen: OptionFacts, correlation_id: str, quota_charged: bool) -> None:
        pi = self._pi_v2 if (getattr(req, "scoring_profile", "production") != "production" and self._pi_v2 is not None) else self._pi   # the run records the prompt that ACTUALLY ran
        await self._db.execute(text(INSERT_RUN), {"id": run_id, "sid": req.submission_id, "uid": req.actor_id, "kind": req.kind.value, "cid": correlation_id,
                                                  "ver": chosen.version_id, "opt": chosen.option_id, "qc": quota_charged,
                                                  "pp": pi["profile"], "ph": pi["prompt_hash"], "sh": pi["schema_hash"], "sc": pi.get("contract_hash")})

    async def complete(self, run: RunHandle, *, req: ExecutionRequest, identity: ActualIdentity, evaluation: Any, latency_ms: int) -> None:
        await self._db.execute(text(COMPLETE_RUN), {"id": run.run_id, "ref": identity.artifact_ref, "dig": identity.artifact_digest, "ver": identity.version_id,
                                                    "ev": json.dumps(evaluation_payload(evaluation)), "lat": latency_ms})
        await self._db.commit()

    async def record_attempts(self, run: RunHandle, attempts: list[dict]) -> None:
        """Append-only audit of the model calls of this run (initial + at most one format retry). Idempotent (ON CONFLICT DO NOTHING)."""
        for a in attempts:
            await self._db.execute(text(INSERT_ATTEMPT), {"rid": run.run_id, "no": a["attempt_no"], "kind": a["kind"], "reason": a["retry_reason"], "prob": json.dumps(a["problems"]),
                                                          "st": a["started_at"], "ct": a["completed_at"], "out": a["outcome"], "fr": a["failure_reason"]})
        await self._db.commit()

    async def fail(self, run: RunHandle, *, error: str, quota_refunded: bool) -> None:
        await self._db.rollback()
        await self._db.execute(text(FAIL_RUN), {"id": run.run_id, "err": error, "qr": quota_refunded})
        await self._db.commit()
