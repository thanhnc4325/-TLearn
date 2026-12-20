"""Round 14 test helpers (scratch PostgreSQL only) for the two-Teacher gold review (owner decision B).

`ensure_gold_criteria` approves a clearly labelled SCRATCH TEST criteria version (authorization reference "SCRATCH-TEST-ONLY") so that agreement can be judged in tests; nothing like it is
ever written to Dev. `second_review` performs the SECOND, independent Teacher review through the same service path a real Teacher uses (claim -> own revision with independent scores -> submit).
The second reviewer copies the first reviewer's transcript only because this is a synthetic test fixture that must agree; a real reviewer never sees the other label."""
import uuid

from sqlalchemy import select

from app.models.enums import TrainingSourceType
from app.models.training_data import TrainingSample, TrainingSampleRevision
from app.services.training_data import claims, gold_review
from app.services.training_data import service as svc

WIDE = {"max_dimension_diff": 100, "max_total_diff": 100, "transcript_rule": "normalized_equal", "consensus_rule": "mean_half_step_down"}
SCORES = {"content": 30.0, "grammar": 20.0, "vocabulary": 15.0, "fluency": 10.0}


async def ensure_gold_criteria(db, admin, criteria: dict | None = None):
    cur = await gold_review.current_config(db)
    if cur is not None and criteria is None:
        return cur
    v = f"scratch-test-{uuid.uuid4().hex[:8]}"
    await gold_review.propose_config(db, admin=admin, version=v, criteria=criteria or WIDE, note="SCRATCH TEST criteria, not an owner decision")
    await gold_review.decide_config(db, admin=admin, version=v, decision="approved", reason="scratch test", authorization_ref="SCRATCH-TEST-ONLY")
    return await gold_review.current_config(db)


async def first_transcript(db, sample_id) -> str | None:
    rows = (await db.scalars(select(TrainingSampleRevision).where(TrainingSampleRevision.sample_id == sample_id).order_by(TrainingSampleRevision.revision_no))).all()
    for r in rows:
        if r.corrected_transcript is not None:
            return r.corrected_transcript
    return None


async def second_review(db, sample_id, teacher, *, admin=None, transcript: str | None = None, scores: dict | None = None, with_scores: bool = True):
    """The second, DIFFERENT Teacher's independent review; returns the sample after submit (pending_admin when the pair agrees)."""
    if admin is not None:
        await ensure_gold_criteria(db, admin)
    sample = await db.get(TrainingSample, sample_id)
    if sample.source_type == TrainingSourceType.STUDENT:
        await claims.claim_sample(db, teacher=teacher, sample_id=sample_id)
    text_ = transcript if transcript is not None else (await first_transcript(db, sample_id) or "synthetic transcript")
    await svc.save_revision(db, sample_id=sample_id, author=teacher, corrected_transcript=text_, scores=(scores or SCORES) if with_scores else None,
                            independent=with_scores)
    return await svc.teacher_submit(db, sample_id=sample_id, teacher=teacher)


async def second_review_http(client, base: str, sid: str, *, transcript: str, scores: dict | None = None) -> dict:
    """Same, through the real Teacher HTTP API of a second Teacher's client."""
    r = await client.post(f"{base}/student-queue/{sid}/claim")
    assert r.status_code == 201, (r.status_code, r.text[:200])
    r = await client.post(f"{base}/samples/{sid}/revisions", json={"correctedTranscript": transcript, "scores": scores or SCORES, "independent": True})
    assert r.status_code == 201, (r.status_code, r.text[:200])
    r = await client.post(f"{base}/samples/{sid}/submit")
    assert r.status_code == 200, (r.status_code, r.text[:200])
    return r.json()


async def grant_login_training(db, student) -> None:
    """The student's OWN account-level AI-training consent (the purpose training needs since Round 14), recorded through the login-consent service exactly as the login form does.
    Synthetic scratch accounts only."""
    from app.services import consent_service

    if not await consent_service.training_consent_effective(db, student.id):
        await consent_service.record(db, student, consent_service.TRAINING, "granted", "login")
        await db.commit()
