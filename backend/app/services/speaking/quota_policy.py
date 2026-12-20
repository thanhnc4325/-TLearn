"""Whose daily AI quota a scoring run is charged to (owner decisions O-9 and the Student-quota compatibility rule). Pure; no I/O.

  original (student)    -> the student, charged exactly like the legacy path: at scoring time, NEVER refunded (unchanged semantics)
  teacher_self          -> the teacher (shared 50/day Teacher counter), refunded once when no valid result was produced
  teacher_rescore       -> the INITIATING teacher (same shared counter, never the student), refunded once on failure

Only the authenticated actor's id is ever used; a client can supply neither a user id nor a quota value. The operation type is recorded on the run row (`run_kind`).
"""

from dataclasses import dataclass

from app.services.speaking.scoring_execution import RunKind


@dataclass(frozen=True)
class QuotaDecision:
    quota_user_id: str
    refund_on_failure: bool


def decide_quota(kind: RunKind, *, actor_id: str, submission_owner_id: str) -> QuotaDecision:
    if kind is RunKind.ORIGINAL:
        return QuotaDecision(quota_user_id=submission_owner_id, refund_on_failure=False)
    if kind in (RunKind.TEACHER_SELF, RunKind.TEACHER_RESCORE):
        return QuotaDecision(quota_user_id=actor_id, refund_on_failure=True)
    raise ValueError(f"unknown run kind: {kind!r}")
