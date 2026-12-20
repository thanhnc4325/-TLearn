"""Two independent Teacher reviews for gold / training data, with adjudication (owner decision B, Round 14).

The REVIEW workflow applies to STUDENT samples. TEACHER-source recordings are self-labelled by their owner and no other Teacher can claim them, so they keep their ordinary owner review but
can NEVER become dataset / gold items (the dataset-member trigger requires a complete two-Teacher review for student AND teacher sources). EXTERNAL samples keep their Admin-only validation.

  Submission -> Teacher review #1 -> Teacher review #2 (a DIFFERENT Teacher) -> agreement evaluation -> adjudication by a THIRD Teacher when they disagree -> Admin approval -> dataset

* Reviewers are independent: each Teacher only ever sees their own revisions (`queries.sample_view`), the AI result only after their own complete scores, and never the other reviewer's labels.
  The adjudicator sees both reviews (that is the point of adjudicating) but not the AI result.
* A Teacher can review a sample once per review round, never their own recording; at most two reviews per round; a reviewer cannot adjudicate. All of this is ALSO enforced by database triggers
  (migration d2a7x9z1v3b5), so a bypass of this module still cannot produce a gold item.
* Agreement is judged ONLY with criteria an Admin approved with the owner's authorization reference. No criteria are approved by the code: until they are, a reviewed pair is recorded as
  `criteria_not_approved` and the sample stays out of Admin review and out of every dataset.
* Teacher reviews never approve anything; the Admin keeps the final data decision. AI scores are never a Teacher label.
* Everything written here is append-only. A review round restarts after an Admin `needs_correction` decision.
"""
from __future__ import annotations

import json
import re
import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import TrainingReviewDecision, TrainingReviewStage, TrainingSampleStatus, TrainingSourceType, UserRole
from app.models.training_claims import TrainingReviewClaim
from app.models.training_data import TrainingSample, TrainingSampleReview, TrainingSampleRevision, TrainingSampleScore
from app.models.user import User
from app.services.evaluation import rubric
from app.services.training_data.domain import DomainError

S = TrainingSampleStatus
GOLD_SOURCES = (TrainingSourceType.STUDENT,)
CONSENSUS_RULES = ("mean_half_step_down",)
TRANSCRIPT_RULES = ("normalized_equal",)
STAGES = ("awaiting_first_review", "awaiting_second_review", "awaiting_criteria", "needs_adjudication", "complete", "not_applicable")

_READY = {"ok": False}


async def ready(db: AsyncSession) -> bool:
    if _READY["ok"]:
        return True
    ok = bool(await db.scalar(text("select to_regclass('training_gold_evaluations') is not null and to_regclass('training_sample_adjudications') is not null")))
    _READY["ok"] = ok
    return ok


def applies(sample: TrainingSample) -> bool:
    return sample.source_type in GOLD_SOURCES


# ---------------------------------------------------------------- criteria (proposed by an Admin, approved with the owner's authorization reference)

def validate_criteria(c: dict) -> dict:
    """The ONLY shape the system understands. Values are the owner's to choose; nothing is defaulted here."""
    if not isinstance(c, dict):
        raise DomainError("invalid_criteria", "criteria must be an object")
    need = {"max_dimension_diff", "max_total_diff", "transcript_rule", "consensus_rule"}
    if set(c) != need:
        raise DomainError("invalid_criteria", f"criteria needs exactly {sorted(need)}")
    for k in ("max_dimension_diff", "max_total_diff"):
        v = c[k]
        if not isinstance(v, (int, float)) or isinstance(v, bool) or v < 0 or v > 100:
            raise DomainError("invalid_criteria", f"{k} must be a number between 0 and 100")
    if c["transcript_rule"] not in TRANSCRIPT_RULES:
        raise DomainError("invalid_criteria", f"transcript_rule must be one of {TRANSCRIPT_RULES}")
    if c["consensus_rule"] not in CONSENSUS_RULES:
        raise DomainError("invalid_criteria", f"consensus_rule must be one of {CONSENSUS_RULES}")
    return {"max_dimension_diff": float(c["max_dimension_diff"]), "max_total_diff": float(c["max_total_diff"]),
            "transcript_rule": c["transcript_rule"], "consensus_rule": c["consensus_rule"]}


def _admin(user: User) -> None:
    if user.role.value != "admin":
        raise DomainError("admin_required", "requires role admin")


async def propose_config(db: AsyncSession, *, admin: User, version: str, criteria: dict, note: str | None = None) -> dict:
    _admin(admin)
    version = (version or "").strip()
    if not version:
        raise DomainError("fields_required", "a version is required")
    crit = validate_criteria(criteria)
    if await db.scalar(text("select 1 from training_gold_review_configs where version = :v"), {"v": version}):
        raise DomainError("already_exists", "this criteria version already exists; propose a new version")
    cid = await db.scalar(text("insert into training_gold_review_configs (version, criteria, note, created_by) values (:v, cast(:c as jsonb), :n, :u) returning id"),
                          {"v": version, "c": json.dumps(crit), "n": note, "u": admin.id})
    await db.commit()
    return {"id": str(cid), "version": version, "criteria": crit, "status": "proposed"}


async def decide_config(db: AsyncSession, *, admin: User, version: str, decision: str, reason: str, authorization_ref: str | None) -> dict:
    """`approved` needs a reason AND the owner's authorization reference (database-enforced); `revoked` needs a reason. Approving re-judges every pair that waited for criteria."""
    _admin(admin)
    if decision not in ("approved", "revoked"):
        raise DomainError("bad_decision", "decision must be approved or revoked")
    if not (reason or "").strip():
        raise DomainError("reason_required", "a reason is required")
    if decision == "approved" and not (authorization_ref or "").strip():
        raise DomainError("authorization_required", "approving criteria needs the owner's authorization reference")
    cid = await db.scalar(text("select id from training_gold_review_configs where version = :v"), {"v": version})
    if cid is None:
        raise DomainError("not_found", "criteria version not found")
    await db.execute(text("insert into training_gold_config_decisions (config_id, decision, actor_user_id, reason, authorization_ref) values (:c, :d, :u, :r, :a)"),
                     {"c": cid, "d": decision, "u": admin.id, "r": reason.strip(), "a": (authorization_ref or "").strip() or None})
    await db.commit()
    rejudged = await rejudge_waiting(db) if decision == "approved" else 0
    return {"version": version, "decision": decision, "rejudged": rejudged}


async def current_config(db: AsyncSession) -> dict | None:
    if not await ready(db):
        return None
    row = (await db.execute(text("select c.id, c.version, c.criteria from training_gold_review_configs c where c.id = training_gold_current_config()"))).first()
    return None if row is None else {"id": row[0], "version": row[1], "criteria": row[2]}


async def list_configs(db: AsyncSession) -> list[dict]:
    if not await ready(db):
        return []
    rows = (await db.execute(text(
        "select c.id, c.version, c.criteria, c.note, c.created_at, "
        "(select d.decision from training_gold_config_decisions d where d.config_id = c.id order by d.id desc limit 1), "
        "(select d.authorization_ref from training_gold_config_decisions d where d.config_id = c.id and d.decision = 'approved' order by d.id desc limit 1), "
        "c.id = training_gold_current_config() from training_gold_review_configs c order by c.created_at desc"))).all()
    return [{"id": str(r[0]), "version": r[1], "criteria": r[2], "note": r[3], "created_at": r[4], "status": r[5] or "proposed",
             "authorization_ref": r[6], "current": bool(r[7])} for r in rows]


# ---------------------------------------------------------------- round facts

async def round_start(db: AsyncSession, sample_id: uuid.UUID) -> datetime | None:
    return await db.scalar(select(func.max(TrainingSampleReview.created_at)).where(
        TrainingSampleReview.sample_id == sample_id, TrainingSampleReview.stage == TrainingReviewStage.ADMIN,
        TrainingSampleReview.decision == TrainingReviewDecision.NEEDS_CORRECTION))


async def round_reviews(db: AsyncSession, sample: TrainingSample) -> list[TrainingSampleReview]:
    rs = await round_start(db, sample.id)
    q = (select(TrainingSampleReview).join(User, User.id == TrainingSampleReview.reviewer_user_id)
         .where(TrainingSampleReview.sample_id == sample.id, TrainingSampleReview.stage == TrainingReviewStage.TEACHER,
                TrainingSampleReview.decision == TrainingReviewDecision.SUBMITTED, User.role == UserRole.TEACHER))
    if rs is not None:
        q = q.where(TrainingSampleReview.created_at > rs)
    return list((await db.scalars(q.order_by(TrainingSampleReview.created_at, TrainingSampleReview.id))).all())


async def _round_rows(db: AsyncSession, sample_id: uuid.UUID, table: str) -> list:
    rs = await round_start(db, sample_id)
    return (await db.execute(text(f"select * from {table} where sample_id = :s and (cast(:rs as timestamptz) is null or created_at > :rs) order by created_at"),
                             {"s": sample_id, "rs": rs})).mappings().all()


async def state(db: AsyncSession, sample: TrainingSample) -> dict:
    """Where the gold review of this sample stands (no reviewer identity: callers add it only for Admins)."""
    if not applies(sample) or not await ready(db):
        return {"stage": "not_applicable", "reviews_done": 0, "reviews_required": 0}
    reviews = await round_reviews(db, sample)
    evals = await _round_rows(db, sample.id, "training_gold_evaluations")
    adjs = await _round_rows(db, sample.id, "training_sample_adjudications")
    last = evals[-1] if evals else None
    if adjs or (last is not None and last["outcome"] == "agreement"):
        stage = "complete"
    elif last is not None and last["outcome"] == "disagreement":
        stage = "needs_adjudication"
    elif len(reviews) >= 2:
        stage = "awaiting_criteria"
    else:
        stage = "awaiting_first_review" if not reviews else "awaiting_second_review"
    return {"stage": stage, "reviews_done": min(len(reviews), 2), "reviews_required": 2, "outcome": last["outcome"] if last else None,
            "criteria_version": None, "adjudicated": bool(adjs), "_reviews": reviews, "_evaluation": last, "_adjudication": adjs[-1] if adjs else None}


def public_state(st: dict) -> dict:
    return {k: v for k, v in st.items() if not k.startswith("_")}


async def reviewed_by(db: AsyncSession, sample: TrainingSample, user_id: uuid.UUID) -> bool:
    return any(r.reviewer_user_id == user_id for r in await round_reviews(db, sample))


# ---------------------------------------------------------------- the two reviews and their evaluation

async def _reviewer_label(db: AsyncSession, sample_id: uuid.UUID, reviewer_id: uuid.UUID) -> dict:
    """The reviewer's own label: latest corrected transcript and latest COMPLETE independent scores (never another person's, never the AI's)."""
    revs = (await db.scalars(select(TrainingSampleRevision).where(TrainingSampleRevision.sample_id == sample_id, TrainingSampleRevision.author_user_id == reviewer_id)
                             .order_by(TrainingSampleRevision.revision_no))).all()
    transcript, scores = None, {}
    for r in revs:
        if r.corrected_transcript is not None:
            transcript = r.corrected_transcript
        rows = {d: s for d, s in (await db.execute(select(TrainingSampleScore.dimension, TrainingSampleScore.score).where(TrainingSampleScore.revision_id == r.id))).all()}
        if r.independent and set(rows) == set(rubric.DIMENSIONS):
            scores = rows
    return {"transcript": transcript, "scores": dict(sorted(scores.items()))}


def _norm(t: str | None) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s']", " ", (t or "").lower())).strip()


def judge(criteria: dict, a: dict, b: dict) -> tuple[bool, dict, dict | None]:
    """Pure. Agreement = every scored dimension within max_dimension_diff AND the totals within max_total_diff AND the transcripts equal after normalisation (per the approved rule).
    A dimension scored by only one reviewer is a disagreement. Tasks without scores (ASR) are judged on the transcript alone."""
    da, db_ = set(a["scores"]), set(b["scores"])
    dims = sorted(da & db_)
    diffs = {d: abs(float(a["scores"][d]) - float(b["scores"][d])) for d in dims}
    total = abs(sum(float(a["scores"][d]) for d in dims) - sum(float(b["scores"][d]) for d in dims))
    same_text = _norm(a["transcript"]) == _norm(b["transcript"])
    reasons = [f"{d}_scored_by_one_reviewer" for d in sorted(da ^ db_)]
    reasons += [f"{d}_diff" for d in dims if diffs[d] > criteria["max_dimension_diff"]]
    if total > criteria["max_total_diff"]:
        reasons.append("total_diff")
    if criteria["transcript_rule"] == "normalized_equal" and not same_text:
        reasons.append("transcript_differs")
    detail = {"dimension_diffs": diffs, "total_diff": total, "transcripts_equal_normalized": same_text, "reasons": reasons}
    if reasons:
        return False, detail, None
    consensus = {"scores": {d: (int((float(a["scores"][d]) + float(b["scores"][d])) / 2 * 2) / 2) for d in dims}, "transcript": a["transcript"],
                 "rule": criteria["consensus_rule"]}
    return True, detail, consensus


async def _evaluate(db: AsyncSession, sample: TrainingSample, reviews: list[TrainingSampleReview]) -> str:
    """Writes ONE evaluation for the pair (inside the caller's transaction). Agreement moves the sample to Admin review; disagreement waits for an adjudicator; no criteria waits for the owner."""
    a, b = reviews[0], reviews[1]
    la, lb = await _reviewer_label(db, sample.id, a.reviewer_user_id), await _reviewer_label(db, sample.id, b.reviewer_user_id)
    cfg = await current_config(db)
    if cfg is None:
        outcome, detail, consensus, cid = "criteria_not_approved", {"reasons": ["no approved agreement criteria"]}, None, None
    else:
        ok, detail, consensus = judge(cfg["criteria"], la, lb)
        outcome, cid = ("agreement" if ok else "disagreement"), cfg["id"]
        detail["criteria_version"] = cfg["version"]
    await db.execute(text("insert into training_gold_evaluations (sample_id, review_ids, reviewer_ids, config_id, outcome, detail, consensus) "
                          "values (:s, :r, :u, :c, :o, cast(:d as jsonb), cast(:k as jsonb))"),
                     {"s": sample.id, "r": [a.id, b.id], "u": [a.reviewer_user_id, b.reviewer_user_id], "c": cid, "o": outcome,
                      "d": json.dumps(detail), "k": json.dumps(consensus) if consensus is not None else None})
    if outcome == "agreement":
        sample.status = S.PENDING_ADMIN          # the database trigger re-checks that the agreement evaluation exists
    return outcome


async def _release_claim(db: AsyncSession, sample_id: uuid.UUID, user: User) -> None:
    claim = await db.scalar(select(TrainingReviewClaim).where(TrainingReviewClaim.sample_id == sample_id, TrainingReviewClaim.released_at.is_(None),
                                                               TrainingReviewClaim.teacher_user_id == user.id).with_for_update())
    if claim is not None:
        claim.released_at, claim.released_by, claim.release_reason = datetime.now(UTC), user.id, "teacher"


async def submit(db: AsyncSession, *, sample: TrainingSample, teacher: User) -> TrainingSample:
    """One independent Teacher review. The caller holds the row lock on `sample` and has validated the review content (transcript reviewed, complete independent scores)."""
    if teacher.role.value != "teacher":
        raise DomainError("teacher_required", "a gold review must be submitted by a Teacher")
    if sample.owner_user_id == teacher.id:
        raise DomainError("own_recording", "a Teacher cannot review their own recording for gold data")
    st = await state(db, sample)
    if st["stage"] in ("awaiting_criteria", "needs_adjudication", "complete"):
        raise DomainError("review_complete", "this sample already has its two independent reviews")
    if any(r.reviewer_user_id == teacher.id for r in st["_reviews"]):
        raise DomainError("already_reviewed", "you already reviewed this sample; a second, different Teacher must review it")
    review = TrainingSampleReview(sample_id=sample.id, stage=TrainingReviewStage.TEACHER, decision=TrainingReviewDecision.SUBMITTED, reviewer_user_id=teacher.id)
    db.add(review)
    await db.flush()
    await _release_claim(db, sample.id, teacher)
    reviews = await round_reviews(db, sample)
    if len(reviews) == 2:
        await _evaluate(db, sample, reviews)
    await db.commit()
    return sample


async def rejudge_waiting(db: AsyncSession) -> int:
    """After criteria are approved: judge every pair that waited (`criteria_not_approved` as its latest evaluation of the round). Idempotent."""
    n = 0
    ids = (await db.scalars(select(TrainingSample.id).where(TrainingSample.status == S.PENDING_TEACHER_REVIEW,
                                                            TrainingSample.source_type.in_(GOLD_SOURCES)))).all()
    for sid in ids:
        sample = await db.scalar(select(TrainingSample).where(TrainingSample.id == sid).with_for_update())
        st = await state(db, sample)
        if st["stage"] == "awaiting_criteria":
            await _evaluate(db, sample, st["_reviews"][:2])
            n += 1
        await db.commit()
    return n


# ---------------------------------------------------------------- adjudication by a third Teacher

async def adjudicate(db: AsyncSession, *, sample_id: uuid.UUID, teacher: User, final_scores: dict, final_transcript: str | None, rationale: str) -> TrainingSample:
    if teacher.role.value != "teacher":
        raise DomainError("teacher_required", "the adjudicator must be a Teacher")
    rubric.validate_scores(final_scores)
    if not (rationale or "").strip():
        raise DomainError("reason_required", "a rationale is required")
    from app.services.training_data.claims import can_access_sample

    sample = await db.scalar(select(TrainingSample).where(TrainingSample.id == sample_id).with_for_update().execution_options(populate_existing=True))
    if sample is None or not await can_access_sample(db, teacher, sample):
        raise DomainError("not_found", "sample not found")
    st = await state(db, sample)
    if st["stage"] != "needs_adjudication" or sample.status != S.PENDING_TEACHER_REVIEW:
        raise DomainError("not_adjudicable", "this sample is not waiting for adjudication")
    if any(r.reviewer_user_id == teacher.id for r in st["_reviews"]) or sample.owner_user_id == teacher.id:
        raise DomainError("not_independent", "a reviewer of the pair (or the owner) cannot adjudicate it")
    await db.execute(text("insert into training_sample_adjudications (sample_id, evaluation_id, adjudicator_user_id, final_scores, final_transcript, rationale) "
                          "values (:s, :e, :u, cast(:f as jsonb), :t, :r)"),
                     {"s": sample.id, "e": st["_evaluation"]["id"], "u": teacher.id, "f": json.dumps(dict(sorted(final_scores.items()))),
                      "t": final_transcript, "r": rationale.strip()})
    await _release_claim(db, sample.id, teacher)
    sample.status = S.PENDING_ADMIN               # the database trigger re-checks that the adjudication exists
    await db.commit()
    return sample


# ---------------------------------------------------------------- views

async def adjudicator_view(db: AsyncSession, sample: TrainingSample) -> dict:
    """What a third Teacher sees to adjudicate: both labels, anonymised as Reviewer A / B, and the measured differences. Never the AI result, never identities."""
    st = await state(db, sample)
    out = {"reviews": []}
    for name, r in zip(("A", "B"), st["_reviews"][:2]):
        out["reviews"].append({"reviewer": name, **await _reviewer_label(db, sample.id, r.reviewer_user_id), "submitted_at": r.created_at})
    if st["_evaluation"] is not None:
        out["evaluation"] = {"outcome": st["_evaluation"]["outcome"], "detail": st["_evaluation"]["detail"]}
    return out


async def admin_view(db: AsyncSession, sample: TrainingSample) -> dict:
    st = await state(db, sample)
    out = public_state(st)
    out["reviews"] = [{"reviewer_user_id": str(r.reviewer_user_id), "submitted_at": r.created_at, **await _reviewer_label(db, sample.id, r.reviewer_user_id)}
                      for r in st["_reviews"]]
    ev, adj = st["_evaluation"], st["_adjudication"]
    out["evaluation"] = None if ev is None else {"outcome": ev["outcome"], "detail": ev["detail"], "consensus": ev["consensus"], "at": ev["created_at"]}
    out["adjudication"] = None if adj is None else {"adjudicator_user_id": str(adj["adjudicator_user_id"]), "final_scores": adj["final_scores"],
                                                    "final_transcript": adj["final_transcript"], "rationale": adj["rationale"], "at": adj["created_at"]}
    return out


async def final_label(db: AsyncSession, sample: TrainingSample) -> dict | None:
    """The label a dataset snapshot uses: the adjudication when there is one, otherwise the consensus of the agreeing pair. None = not a gold item."""
    if not applies(sample) or not await ready(db):
        return None
    st = await state(db, sample)
    if st["_adjudication"] is not None:
        a = st["_adjudication"]
        return {"basis": "adjudication", "scores": a["final_scores"], "transcript": a["final_transcript"], "reviewers": 2}
    ev = st["_evaluation"]
    if ev is not None and ev["outcome"] == "agreement":
        return {"basis": "agreement", "scores": ev["consensus"]["scores"], "transcript": ev["consensus"]["transcript"], "reviewers": 2,
                "criteria_version": (ev["detail"] or {}).get("criteria_version")}
    return None
