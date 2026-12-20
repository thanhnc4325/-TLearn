"""Read side of the Speaking review stage: what each role may see. Built per role, so internal data can never reach a Student by accident (nothing is filtered out later)."""
from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user import User
from app.schemas.speaking import SpeakingEvaluationOut
from app.services.speaking_review import domain as d
from app.services.speaking_review import eligibility, service
from app.services.speaking_review.domain import ReviewError
from app.services.training_data.queries import student_ref

_JOIN = "from speaking_reviews d join speaking_submissions s on s.id = d.submission_id "
# the ONE stored AI result (the database refuses to change it once the submission is in review); shown only after the workflow has accepted it
_AI = "case when d.ai_evaluated_at is not null then s.evaluation end"


def _iso(v: datetime | None) -> str | None:
    return v.isoformat() if v else None


def _ai(row) -> dict | None:  # noqa: ANN001
    """The stored AI result of the submission (immutable, never recomputed)."""
    raw = row["ai_evaluation"]
    if not raw:
        return None
    raw_scores = d.rubric_scores(raw)
    return {
        "evaluation": SpeakingEvaluationOut(**raw).model_dump(mode="json", by_alias=True), "rubricTotal": round(sum(raw_scores.values()), 2) if len(raw_scores) == len(d.RUBRIC) else None,
        "model": row["ai_model"], "evaluatedAt": _iso(row["ai_evaluated_at"]), "excludedWords": list((raw.get("scoring_input") or {}).get("excluded_words") or []),
    }


def _review(r, ai_raw: dict | None) -> dict:  # noqa: ANN001
    scores = {k: float(r[k]) for k in d.RUBRIC}
    return {"round": r["review_round"], "labelType": r["label_type"], "scores": scores, "maxScores": d.RUBRIC, "overall": float(r["overall"]), "labels": [{"key": k, "text": d.LABELS.get(k, k)} for k in r["labels"]],
            "explanation": r["explanation"], "feedback": r["feedback"], "submittedAt": _iso(r["created_at"]), "difference": d.score_difference(d.rubric_scores(ai_raw), scores)}


async def _row(db: AsyncSession, submission_id: uuid.UUID):  # noqa: ANN202
    return (await db.execute(text(f"select d.*, {_AI} as ai_evaluation, s.topic, s.submitted_at, s.transcript_text, s.duration_seconds, s.status::text as speaking_status, s.processing_error " + _JOIN + "where d.submission_id = :i"),
                             {"i": submission_id})).mappings().first()


async def _reviews(db: AsyncSession, submission_id: uuid.UUID, ai_raw: dict | None) -> list[dict]:
    rows = (await db.execute(text("select * from speaking_review_assessments where submission_id = :i order by review_round"), {"i": submission_id})).mappings().all()
    return [_review(r, ai_raw) for r in rows]


async def _decisions(db: AsyncSession, submission_id: uuid.UUID) -> list[dict]:
    rows = (await db.execute(text("select review_round, decision, explanation, created_at from speaking_review_decisions where submission_id = :i order by review_round"), {"i": submission_id})).mappings().all()
    return [{"round": r["review_round"], "decision": r["decision"], "explanation": r["explanation"], "decidedAt": _iso(r["created_at"])} for r in rows]


async def _events(db: AsyncSession, submission_id: uuid.UUID) -> list:
    return (await db.execute(text("select from_status, to_status, actor_kind, note, failure_code, created_at from speaking_review_events where submission_id = :i order by seq"), {"i": submission_id})).mappings().all()


def _can_retry(row) -> bool:  # noqa: ANN001
    return row["status"] == "AI_FAILED" and row["failure_code"] == "ai_unavailable" and row["ai_attempts"] < d.MAX_AI_ATTEMPTS


# ------------------------------------------------------------------------------------------------ Student
# What went wrong on the staff side is an operational matter: the Student sees the last step that concerns them.
_STUDENT_STATUS = {**d.LEGACY_STATUS, "TEACHER_ASSIGNMENT_FAILED": "AI_EVALUATED", "ADMIN_ASSIGNMENT_FAILED": "TEACHER_REVIEW_COMPLETED", "REVISION_REQUESTED": "TEACHER_REVIEWING"}


def student_status(status: str) -> str:
    return _STUDENT_STATUS.get(status, status)


async def student_statuses(db: AsyncSession, submission_ids: list[uuid.UUID]) -> dict[uuid.UUID, str]:
    """Review status of the given submissions, for the Student's own Speaking history (a submission made before routing existed has none)."""
    if not submission_ids or not await service.installed(db):
        return {}
    rows = (await db.execute(text("select submission_id, status from speaking_reviews where submission_id = any(:i)"), {"i": submission_ids})).all()
    return {r.submission_id: student_status(r.status) for r in rows}


async def student_detail(db: AsyncSession, student: User, submission_id: uuid.UUID) -> dict:
    row = await _row(db, submission_id)
    if row is None or row["student_id"] != student.id:
        raise ReviewError("not_found", "Không tìm thấy bài nộp.", 404)
    decisions = await _decisions(db, submission_id)
    final = decisions[-1] if row["status"] in d.FINAL and decisions else None
    reviews = await _reviews(db, submission_id, row["ai_evaluation"]) if row["status"] == "ADMIN_APPROVED" else []   # a Teacher evaluation is released to the Student once the Admin has approved it
    # After a rejection the Student gets the Teacher's written feedback (the form tells the Teacher it is for the Student) and nothing else: no scores, labels, AI comparison, internal explanation or name.
    feedback = (await _reviews(db, submission_id, None))[-1:] if row["status"] == "ADMIN_REJECTED" else []
    timeline: list[dict] = []
    for e in await _events(db, submission_id):
        st = student_status(e["to_status"])
        if not timeline or timeline[-1]["status"] != st:
            timeline.append({"status": st, "at": _iso(e["created_at"])})
    failed = row["status"] == "AI_FAILED"
    return {
        "submissionId": str(submission_id), "topic": row["topic"], "submittedAt": _iso(row["submitted_at"]), "status": student_status(row["status"]), "transcript": row["transcript_text"],
        "durationSeconds": row["duration_seconds"], "ai": _ai(row), "failure": {"message": row["failure_message"], "canRetry": _can_retry(row)} if failed else None,
        "teacherReview": {k: v for k, v in reviews[-1].items() if k != "explanation"} if reviews else None,
        "teacherFeedback": {"feedback": feedback[0]["feedback"], "submittedAt": feedback[0]["submittedAt"]} if feedback else None,
        "adminDecision": {"decision": final["decision"], "explanation": final["explanation"], "decidedAt": final["decidedAt"]} if final else None, "timeline": timeline,
    }


# ------------------------------------------------------------------------------------------------ Teacher
def _list_item(r) -> dict:  # noqa: ANN001
    return {"submissionId": str(r["submission_id"]), "studentRef": student_ref(r["student_id"]), "topic": r["topic"], "submittedAt": _iso(r["submitted_at"]), "status": r["status"], "round": r["review_round"],
            "aiOverall": r["overall"], "aiMax": r["max"], "updatedAt": _iso(r["updated_at"]), "failureCode": r["failure_code"], "failureMessage": r["failure_message"]}


_LIST = (f"select d.submission_id, d.student_id, d.status, d.review_round, d.updated_at, d.failure_code, d.failure_message, s.topic, s.submitted_at, ({_AI}) -> 'overall_score' as overall, "
         f"({_AI}) -> 'max_score' as max " + _JOIN)


async def teacher_queue(db: AsyncSession, teacher: User) -> dict:
    rows = (await db.execute(text(_LIST + "where d.teacher_id = :t and d.status <> 'TEACHER_ASSIGNMENT_FAILED' order by (d.status = any(:open)) desc, d.updated_at desc limit 200"),
                             {"t": teacher.id, "open": list(d.TEACHER_OPEN)})).mappings().all()
    items = [{**_list_item(r), "open": r["status"] in d.TEACHER_OPEN} for r in rows]
    return {"items": items, "openCount": sum(i["open"] for i in items)}


async def teacher_detail(db: AsyncSession, teacher: User, submission_id: uuid.UUID) -> dict:
    row = await _row(db, submission_id)
    if row is None or row["teacher_id"] != teacher.id:
        raise ReviewError("not_found", "Không tìm thấy bài nộp.", 404)
    return {**_staff_common(row), "reviews": await _reviews(db, submission_id, row["ai_evaluation"]), "decisions": await _decisions(db, submission_id),
            "labels": [{"key": k, "text": v} for k, v in d.LABELS.items()], "maxScores": d.RUBRIC, "canReview": row["status"] in d.TEACHER_OPEN}


def _staff_common(row) -> dict:  # noqa: ANN001
    return {"submissionId": str(row["submission_id"]), "studentRef": student_ref(row["student_id"]), "topic": row["topic"], "submittedAt": _iso(row["submitted_at"]), "status": row["status"], "round": row["review_round"],
            "transcript": row["transcript_text"], "durationSeconds": row["duration_seconds"], "ai": _ai(row), "assignedAt": _iso(row["teacher_assigned_at"]), "reviewLabel": d.REVIEW_LABEL}


# ------------------------------------------------------------------------------------------------ Admin
async def admin_detail(db: AsyncSession, submission_id: uuid.UUID) -> dict:
    """The caller has already been checked to be the designated Admin."""
    from app.services.speaking.processing_lease import has_lease

    row = await _row(db, submission_id)
    if row is None:
        raise ReviewError("not_found", "Không tìm thấy bài nộp.", 404)
    runs = (await db.execute(text("select status, error, latency_ms, created_at, completed_at from speaking_evaluation_runs where submission_id = :i and run_kind = 'original' order by created_at"),
                             {"i": submission_id})).mappings().all()
    events = await _events(db, submission_id)
    worker = "idle"
    if row["speaking_status"] == "processing":
        try:
            worker = "running" if await has_lease(submission_id) else "waiting"
        except Exception:  # noqa: BLE001
            worker = "unknown"
    ok = [e for e in events if not e["to_status"].endswith("_FAILED")]
    dataset, reviews = await eligibility.dataset_status(db, submission_id), await _reviews(db, submission_id, row["ai_evaluation"])
    stages = {"submitted": True, "aiScored": row["ai_evaluated_at"] is not None, "teacherReviewed": bool(reviews), "adminApproved": row["status"] == "ADMIN_APPROVED",
              "datasetEligible": dataset["state"] == "eligible", "ingested": dataset["versions"] > 0, "usedInTraining": await eligibility.training_jobs_using(db, submission_id) > 0}
    return {
        **_staff_common(row), "reviews": reviews, "decisions": await _decisions(db, submission_id), "canDecide": row["status"] in d.ADMIN_OPEN,
        "job": {"speakingStatus": row["speaking_status"], "worker": worker, "attempts": row["ai_attempts"],
                "runs": [{"status": r["status"], "error": (r["error"] or "")[:300] or None, "latencyMs": r["latency_ms"], "startedAt": _iso(r["created_at"]), "completedAt": _iso(r["completed_at"])} for r in runs]},
        "teacherAssignment": {"assigned": row["teacher_id"] is not None, "at": _iso(row["teacher_assigned_at"])}, "adminAssignment": {"assigned": row["admin_id"] is not None, "at": _iso(row["admin_assigned_at"])},
        "failure": {"code": row["failure_code"], "message": row["failure_message"]} if row["failure_code"] else None, "canRecover": row["status"].endswith("_ASSIGNMENT_FAILED") or _can_retry(row),
        "lastSuccess": {"status": d.LEGACY_STATUS.get(ok[-1]["to_status"], ok[-1]["to_status"]), "at": _iso(ok[-1]["created_at"])} if ok else None,
        "dataset": dataset, "stages": stages,
        "events": [{"from": d.LEGACY_STATUS.get(e["from_status"], e["from_status"]), "to": d.LEGACY_STATUS.get(e["to_status"], e["to_status"]), "actor": e["actor_kind"], "note": e["note"], "failureCode": e["failure_code"], "at": _iso(e["created_at"])} for e in events],
    }


GROUPS = {
    "ai_processing": ("SUBMITTED", "AI_PROCESSING"), "ai_failed": ("AI_FAILED",), "waiting_teacher": ("AI_EVALUATED", "WAITING_FOR_TEACHER", "REVISION_REQUESTED"), "teacher_reviewing": ("TEACHER_REVIEWING",),
    "teacher_completed": ("TEACHER_REVIEW_COMPLETED", "ADMIN_ASSIGNMENT_FAILED", "WAITING_FOR_ADMIN", "ADMIN_REVIEWING", "ADMIN_APPROVED", "ADMIN_REJECTED"),   # overlaps the Admin groups on purpose
    "waiting_admin": ("TEACHER_REVIEW_COMPLETED", "WAITING_FOR_ADMIN"), "admin_reviewing": ("ADMIN_REVIEWING",), "approved": ("ADMIN_APPROVED",), "rejected": ("ADMIN_REJECTED",),
    "assignment_failed": ("TEACHER_ASSIGNMENT_FAILED", "ADMIN_ASSIGNMENT_FAILED"),
}


DATASET_GROUPS = ("dataset_eligible", "dataset_blocked")


async def admin_list(db: AsyncSession, *, group: str | None, page: int, page_size: int) -> dict:
    if group is not None and group not in GROUPS and group not in DATASET_GROUPS:
        raise ReviewError("invalid_group", "Bộ lọc không hợp lệ.", 422)
    eligible = await eligibility.eligible_submissions(db)
    cond, p = "where true ", {}
    if group in GROUPS:
        cond, p = "where d.status = any(:g) ", {"g": list(GROUPS[group])}
    elif group is not None:
        cond, p = f"where {'' if group == 'dataset_eligible' else 'not '}(d.submission_id = any(:e)) ", {"e": list(eligible)}
    total = await db.scalar(text("select count(*) from speaking_reviews d " + cond), p)
    rows = (await db.execute(text(_LIST + cond + "order by d.updated_at desc limit :n offset :o"), {**p, "n": page_size, "o": (page - 1) * page_size})).mappings().all()
    return {"items": [{**_list_item(r), "dataset": "eligible" if r["submission_id"] in eligible else "blocked"} for r in rows], "total": total, "page": page, "pageSize": page_size}


async def overview(db: AsyncSession) -> dict:
    from app.core.config import get_settings
    from app.services.admin_ai_service import _check_worker
    from app.services.ai import gpu_guard
    from app.services.ai.model_warmup import loaded_models

    by_status = dict((await db.execute(text("select status, count(*) from speaking_reviews group by status"))).tuples().all())
    total, eligible = sum(by_status.values()), len(await eligibility.eligible_submissions(db))
    cfg = await service.current_config(db)
    worker, models, s = await _check_worker(), await loaded_models(), get_settings()
    temp = await gpu_guard.temperature() if gpu_guard.is_active() else None
    return {
        "gpu": {"temperatureC": temp, "state": gpu_guard.state_of(temp), "warnC": gpu_guard.WARN_C, "stopC": gpu_guard.STOP_C},
        "enabled": bool(cfg and cfg.enabled), "enrolFrom": _iso(cfg.enrol_from) if cfg else None, "total": total,
        "groups": {**{g: sum(by_status.get(x, 0) for x in st) for g, st in GROUPS.items()}, "dataset_eligible": eligible, "dataset_blocked": total - eligible},
        "teacherAvailable": bool(cfg) and await service.person_available(db, cfg.teacher_id, "teacher"), "adminAvailable": bool(cfg) and await service.person_available(db, cfg.admin_id, "admin"),
        "worker": {"alive": worker.alive, "queued": worker.queued_jobs, "ongoing": worker.jobs_ongoing}, "ai": {"reachable": models is not None, "model": s.ollama_chat_model, "loaded": bool(models and s.ollama_chat_model in models)},
        "production": {"autoSubmission": s.training_auto_submission_enabled, "reconciliation": s.training_reconciliation_enabled},
    }
