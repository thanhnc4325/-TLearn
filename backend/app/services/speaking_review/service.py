"""Review stage of a Speaking submission. One row per submission; the DATABASE owns the status graph, the immutability of the AI result and the audit trail (migration o5f8h0j2l4n6); this module
decides WHEN to take a step. Every function that moves a row locks it first, so repeated clicks, a worker and the sweep can never take the same step twice."""
from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.user import User
from app.services import consent_service
from app.services.speaking_review import domain as d
from app.services.speaking_review.domain import ReviewError
from app.services.storage_service import storage_service

logger = logging.getLogger("tlearn.speaking_review")


@dataclass(frozen=True)
class Config:
    enabled: bool
    teacher_id: uuid.UUID | None
    admin_id: uuid.UUID | None
    enrol_from: datetime


# ------------------------------------------------------------------------------------------------ configuration and people
async def current_config(db: AsyncSession) -> Config | None:
    """The latest configuration row; None when routing was never configured (or the migration is not applied here)."""
    if not await db.scalar(text("select to_regclass('public.speaking_review_routing') is not null")):
        return None
    r = (await db.execute(text("select enabled, teacher_id, admin_id, enrol_from from speaking_review_routing order by seq desc limit 1"))).first()
    return Config(r.enabled, r.teacher_id, r.admin_id, r.enrol_from) if r else None


async def installed(db: AsyncSession) -> bool:
    return bool(await db.scalar(text("select to_regclass('public.speaking_reviews') is not null")))


async def is_enabled(db: AsyncSession) -> bool:
    cfg = await current_config(db)
    return bool(cfg and cfg.enabled)


async def is_designated(db: AsyncSession, user: User) -> bool:
    """Is this user the ONE designated Teacher or the ONE designated Admin of the current configuration?"""
    cfg = await current_config(db)
    return bool(cfg) and user.id == {"teacher": cfg.teacher_id, "admin": cfg.admin_id}.get(user.role.value)


async def person_available(db: AsyncSession, user_id: uuid.UUID | None, role: str) -> bool:
    if user_id is None:
        return False
    return bool(await db.scalar(text("select exists (select 1 from users where id = :i and role::text = :r and is_active and (role::text = 'admin' or account_status::text = 'active'))"),
                                {"i": user_id, "r": role}))


async def _service_consent_ok(db: AsyncSession, student_id: uuid.UUID) -> bool:
    """Service Processing Consent stays independently enforced: without it nobody but the student may be given the recording."""
    return not get_settings().consent_enforcement_enabled or await consent_service.service_consent_effective(db, student_id)


# ------------------------------------------------------------------------------------------------ transitions
async def _lock(db: AsyncSession, submission_id: uuid.UUID):  # noqa: ANN202
    return (await db.execute(text("select * from speaking_reviews where submission_id = :i for update"), {"i": submission_id})).mappings().first()


async def _now(db: AsyncSession) -> datetime:
    return await db.scalar(text("select clock_timestamp()"))


async def _move(db: AsyncSession, submission_id: uuid.UUID, to: str, *, actor_kind: str = "system", actor_id: uuid.UUID | None = None, note: str | None = None, failure: str | None = None,
                failure_message: str | None = None, json_columns: dict | None = None, **columns) -> None:  # noqa: ANN003
    """One status change. The audit row is written by the database trigger from the last_* columns. Column names are literals of this module, never input."""
    values = {"status": to, "last_actor_kind": actor_kind, "last_actor_id": actor_id, "last_note": note[:2000] if note else None, "failure_code": failure,
              "failure_message": (failure_message or d.FAILURES.get(failure)) if failure else None, **columns}
    clauses = [f"{k} = :{k}" for k in values]
    for k, v in (json_columns or {}).items():
        clauses.append(f"{k} = cast(:{k} as jsonb)")
        values[k] = json.dumps(v, ensure_ascii=False)
    await db.execute(text(f"update speaking_reviews set {', '.join(clauses)} where submission_id = :i"), {"i": submission_id, **values})  # noqa: S608


async def enrol(db: AsyncSession, *, submission_id: uuid.UUID, student_id: uuid.UUID, model_option_id: str | None, note: str | None = None) -> bool:
    """Insert the workflow row (idempotent). Caller commits."""
    r = await db.execute(text("insert into speaking_reviews (submission_id, student_id, model_option_id, last_actor_kind, last_actor_id, last_note) "
                              "values (:s, :u, :m, 'student', :u, :n) on conflict (submission_id) do nothing"),
                         {"s": submission_id, "u": student_id, "m": model_option_id, "n": note})
    return r.rowcount == 1


async def _model_of(db: AsyncSession, submission_id: uuid.UUID) -> dict:
    """The model that really produced the stored score (from the persisted run); a submission scored by the legacy path has no run, so the configured model is named and marked as such."""
    r = (await db.execute(text("select id, actual_model_ref, actual_model_digest, latency_ms from speaking_evaluation_runs where submission_id = :s and status = 'completed' "
                               "and run_kind = 'original' order by completed_at desc nulls last limit 1"), {"s": submission_id})).first()
    if r is None:
        return {"name": get_settings().ollama_chat_model, "source": "configured_model"}
    return {"name": r.actual_model_ref, "digest": (r.actual_model_digest or "")[:12] or None, "latencyMs": r.latency_ms, "runId": str(r.id), "source": "evaluation_run"}


async def _advance_ai(db: AsyncSession, row) -> bool:  # noqa: ANN001
    sid, st = row["submission_id"], row["status"]
    sub = (await db.execute(text("select status::text as status, processing_error, evaluation from speaking_submissions where id = :i"), {"i": sid})).mappings().one()
    if st == "SUBMITTED":
        if sub["status"] == "processing":
            return False                                    # queued; the worker reports the start itself
        await _move(db, sid, "AI_PROCESSING")
    elif sub["status"] == "processing":
        return False
    elif sub["status"] == "completed" and sub["evaluation"]:
        await _move(db, sid, "AI_EVALUATED", ai_evaluated_at=await _now(db), json_columns={"ai_model": await _model_of(db, sid)})
    elif sub["status"] == "completed":
        await _move(db, sid, "AI_FAILED", failure="ai_result_missing")
    else:
        await _move(db, sid, "AI_FAILED", failure=d.failure_code_for(sub["processing_error"]), failure_message=sub["processing_error"], note=sub["processing_error"])
    return True


async def _advance_assignment(db: AsyncSession, row, role: str, cfg: Config | None) -> bool:  # noqa: ANN001
    sid, st, failed = row["submission_id"], row["status"], f"{role.upper()}_ASSIGNMENT_FAILED"
    person = getattr(cfg, f"{role}_id") if cfg else None
    if cfg is None or not cfg.enabled:
        problem = "routing_disabled"
    elif not await _service_consent_ok(db, row["student_id"]):
        problem = "service_consent_not_effective"
    elif not await person_available(db, person, role):
        problem = f"{role}_unavailable"
    else:
        problem = None
    if problem is None:
        if st != failed and row[f"{role}_id"] not in (None, person):     # the designation changed since the last round: the database only allows a reassignment out of the failure state
            await _move(db, sid, failed, failure=f"{role}_unavailable", note="người được chỉ định đã thay đổi")
        await _move(db, sid, f"WAITING_FOR_{role.upper()}", **{f"{role}_id": person, f"{role}_assigned_at": await _now(db)})
        return True
    if st != failed:
        logger.error("review assignment failed submission=%s role=%s reason=%s", sid, role, problem)
        await _move(db, sid, failed, failure=problem)
        return True
    if row["failure_code"] != problem:
        await db.execute(text("update speaking_reviews set failure_code = :c, failure_message = :m where submission_id = :i"), {"c": problem, "m": d.FAILURES[problem], "i": sid})
    return False


async def _advance_once(db: AsyncSession, row, cfg: Config | None) -> bool:  # noqa: ANN001
    sid, st = row["submission_id"], row["status"]
    if st in ("SUBMITTED", "AI_PROCESSING"):
        return await _advance_ai(db, row)
    if st in ("AI_EVALUATED", "TEACHER_ASSIGNMENT_FAILED"):
        return await _advance_assignment(db, row, "teacher", cfg)
    if st in ("TEACHER_REVIEW_COMPLETED", "ADMIN_ASSIGNMENT_FAILED"):
        return await _advance_assignment(db, row, "admin", cfg)
    if st in d.TEACHER_OPEN and not await person_available(db, row["teacher_id"], "teacher"):
        logger.error("review: the assigned Teacher became unavailable submission=%s", sid)
        extra = {"review_round": row["review_round"] + 1} if st == "REVISION_REQUESTED" else {}
        await _move(db, sid, "TEACHER_ASSIGNMENT_FAILED", failure="teacher_unavailable", **extra)
        return False                                        # stop here: the problem stays visible until the person (or the designation) is usable again
    if st in d.ADMIN_OPEN and not await person_available(db, row["admin_id"], "admin"):
        logger.error("review: the assigned Admin became unavailable submission=%s", sid)
        await _move(db, sid, "ADMIN_ASSIGNMENT_FAILED", failure="admin_unavailable")
        return False
    return False


async def advance(db: AsyncSession, submission_id: uuid.UUID) -> str | None:
    """Bring one row up to date with the facts and take every step the backend owns: AI outcome -> Teacher assignment, completed review -> Admin assignment. Idempotent; commits."""
    row = await _lock(db, submission_id)
    if row is None:
        await db.rollback()
        return None
    cfg = await current_config(db)
    for _ in range(8):                                      # the automatic part of the graph is shorter than this; the bound only guards against a programming error
        if not await _advance_once(db, row, cfg):
            break
        row = await _lock(db, submission_id)
    status = await db.scalar(text("select status from speaking_reviews where submission_id = :i"), {"i": submission_id})
    await db.commit()
    return status


async def mark_processing(db: AsyncSession, submission_id: uuid.UUID) -> None:
    row = await _lock(db, submission_id)
    if row is not None and row["status"] == "SUBMITTED":
        await _move(db, submission_id, "AI_PROCESSING")
    await db.commit()


async def sweep(db: AsyncSession, *, limit: int = 200) -> dict:
    """Once a minute: enrol any Student submission the request path could not enrol, then finish every automatic step that was interrupted. A no-op while routing is not enabled."""
    cfg = await current_config(db)
    if cfg is None or not cfg.enabled:
        await db.rollback()
        return {"enabled": False}
    missing = (await db.execute(text("select s.id, s.user_id from speaking_submissions s join users u on u.id = s.user_id and u.role::text = 'student' "
                                     "where s.submitted_at >= :f and not exists (select 1 from speaking_reviews x where x.submission_id = s.id) order by s.submitted_at limit :n"),
                                {"f": cfg.enrol_from, "n": limit})).all()
    for sid, uid in missing:
        await enrol(db, submission_id=sid, student_id=uid, model_option_id=None, note="bổ sung bởi tác vụ định kỳ")
    await db.commit()
    rows = (await db.execute(text(
        "select d.submission_id, d.status from speaking_reviews d where d.status = any(:a) "
        "or (d.status = any(:t) and not exists (select 1 from users u where u.id = d.teacher_id and u.role::text = 'teacher' and u.is_active and u.account_status::text = 'active')) "
        "or (d.status = any(:m) and not exists (select 1 from users u where u.id = d.admin_id and u.role::text = 'admin' and u.is_active)) order by d.updated_at limit :n"),
        {"a": list(d.AUTOMATIC), "t": list(d.TEACHER_OPEN), "m": list(d.ADMIN_OPEN), "n": limit})).all()
    await db.commit()
    moved = 0
    for sid, before in rows:
        try:
            moved += (await advance(db, sid)) != before
        except Exception:  # noqa: BLE001 -- one bad row must not stop the others
            await db.rollback()
            logger.exception("review sweep failed for submission %s", sid)
    return {"enabled": True, "enrolled": len(missing), "checked": len(rows), "moved": moved}


# ------------------------------------------------------------------------------------------------ AI retry
async def retry_ai(db: AsyncSession, *, actor: User, submission_id: uuid.UUID) -> str:
    """Score the SAME stored recording again after a system-side failure. Only a FAILED submission (which has no score) can be retried, so no score is ever replaced. The failed run and the
    failure reason stay in the history."""
    from app.services.speaking.processing_lease import touch_lease
    from app.workers.pool import get_arq_pool

    row = await _lock(db, submission_id)
    if row is None or (actor.role.value == "student" and row["student_id"] != actor.id):
        raise ReviewError("not_found", "Không tìm thấy bài nộp.", 404)
    if row["status"] in ("SUBMITTED", "AI_PROCESSING"):
        status = row["status"]
        await db.rollback()
        return status                                       # a second click while the first retry runs changes nothing
    if row["status"] != "AI_FAILED":
        raise ReviewError("not_retryable", "Bài này không ở trạng thái cần chấm lại.")
    if row["failure_code"] != "ai_unavailable":
        raise ReviewError("recording_unusable", d.FAILURES["recording_unusable"])
    if row["ai_attempts"] >= d.MAX_AI_ATTEMPTS:
        raise ReviewError("too_many_attempts", "Bài này đã được thử chấm quá nhiều lần. Hãy ghi âm và nộp bài mới.")
    option = row["model_option_id"]
    path = await db.scalar(text("select audio_file_path from speaking_submissions where id = :i"), {"i": submission_id})
    if not path or not storage_service.exists(path):
        raise ReviewError("audio_missing", "Không còn file ghi âm gốc để chấm lại.")
    await touch_lease(submission_id)                        # the stuck-processing reaper goes by the age of the submission: tell it this one has just been taken up again
    done = await db.execute(text("update speaking_submissions set status = 'processing', processing_error = null where id = :i and status = 'failed' and evaluation is null"), {"i": submission_id})
    if done.rowcount != 1:
        raise ReviewError("not_retryable", "Bài này không ở trạng thái cần chấm lại.")
    # a run left `in_progress` by a killed worker would refuse the new run (one live run per submission)
    await db.execute(text("update speaking_evaluation_runs set status = 'failed', error = 'abandoned:scoring_retry', completed_at = now() "
                          "where submission_id = :i and status = 'in_progress' and run_kind = 'original'"), {"i": submission_id})
    await _move(db, submission_id, "AI_PROCESSING", actor_kind=actor.role.value, actor_id=actor.id, note="chấm lại", ai_attempts=row["ai_attempts"] + 1)
    await db.commit()
    try:
        pool = await get_arq_pool()
        args = (str(submission_id),) if option is None else (str(submission_id), option, None)
        await pool.enqueue_job("evaluate_speaking_submission_task", *args)
    except Exception as exc:  # noqa: BLE001 -- the queue is down: put the submission back into its honest, retryable state
        from app.services.speaking.user_errors import GENERIC_PROCESSING_ERROR

        logger.exception("scoring retry could not be queued for %s", submission_id)
        await db.execute(text("update speaking_submissions set status = 'failed', processing_error = :m where id = :i and status = 'processing'"), {"i": submission_id, "m": GENERIC_PROCESSING_ERROR})
        await db.commit()
        await advance(db, submission_id)
        raise ReviewError("queue_unavailable", "Hàng đợi chấm điểm đang không hoạt động. Vui lòng thử lại sau.", 503) from exc
    return "AI_PROCESSING"


# ------------------------------------------------------------------------------------------------ Teacher
async def _assigned(db: AsyncSession, user: User, submission_id: uuid.UUID):  # noqa: ANN202
    """The locked row if (and only if) this user is the person assigned to it; anything else is 404 (no existence leak)."""
    role = user.role.value
    row = await _lock(db, submission_id)
    if row is None or role not in ("teacher", "admin") or row[f"{role}_id"] != user.id:
        raise ReviewError("not_found", "Không tìm thấy bài nộp.", 404)
    return row


async def _require_service_consent(db: AsyncSession, student_id: uuid.UUID) -> None:
    if not await _service_consent_ok(db, student_id):
        raise ReviewError("service_consent_not_effective", "Học viên đã rút đồng ý xử lý dữ liệu dịch vụ nên không thể xử lý tiếp bài này.", 403)


async def start_teacher_review(db: AsyncSession, *, teacher: User, submission_id: uuid.UUID) -> str:
    row = await _assigned(db, teacher, submission_id)
    if row["status"] == "TEACHER_REVIEWING":
        return "TEACHER_REVIEWING"
    if row["status"] not in ("WAITING_FOR_TEACHER", "REVISION_REQUESTED"):
        raise ReviewError("wrong_state", "Bài này không còn chờ Giáo viên chấm.")
    await _require_service_consent(db, row["student_id"])
    extra = {"review_round": row["review_round"] + 1} if row["status"] == "REVISION_REQUESTED" else {}
    await _move(db, submission_id, "TEACHER_REVIEWING", actor_kind="teacher", actor_id=teacher.id, **extra)
    await db.commit()
    return "TEACHER_REVIEWING"


async def submit_teacher_review(db: AsyncSession, *, teacher: User, submission_id: uuid.UUID, scores: dict[str, float], labels: list[str], explanation: str, feedback: str) -> str:
    clean = d.check_review(scores, labels, explanation, feedback)
    row = await _assigned(db, teacher, submission_id)
    if row["status"] != "TEACHER_REVIEWING":
        raise ReviewError("wrong_state", "Bài này đã được gửi, hoặc chưa được mở để chấm.")
    await _require_service_consent(db, row["student_id"])
    await db.execute(text("insert into speaking_review_assessments (submission_id, review_round, teacher_id, content, grammar, vocabulary, fluency, labels, explanation, feedback) "
                          "values (:s, :r, :t, :content, :grammar, :vocabulary, :fluency, cast(:l as jsonb), :e, :f)"),
                     {"s": submission_id, "r": row["review_round"], "t": teacher.id, **{k: scores[k] for k in d.RUBRIC}, "l": json.dumps(clean), "e": explanation.strip(), "f": feedback.strip()})
    await _move(db, submission_id, "TEACHER_REVIEW_COMPLETED", actor_kind="teacher", actor_id=teacher.id)
    await db.commit()                                       # the review is safe even if the Admin assignment below fails
    return await advance(db, submission_id) or "TEACHER_REVIEW_COMPLETED"


# ------------------------------------------------------------------------------------------------ Admin
async def start_admin_review(db: AsyncSession, *, admin: User, submission_id: uuid.UUID) -> str:
    row = await _assigned(db, admin, submission_id)
    if row["status"] == "ADMIN_REVIEWING":
        return "ADMIN_REVIEWING"
    if row["status"] != "WAITING_FOR_ADMIN":
        raise ReviewError("wrong_state", "Bài này không ở trạng thái chờ Admin.")
    await _require_service_consent(db, row["student_id"])
    await _move(db, submission_id, "ADMIN_REVIEWING", actor_kind="admin", actor_id=admin.id)
    await db.commit()
    return "ADMIN_REVIEWING"


async def decide(db: AsyncSession, *, admin: User, submission_id: uuid.UUID, decision: str, explanation: str | None) -> str:
    """Records the decision and nothing else. Approval of a single-Teacher review is not a training approval: dataset eligibility is evaluated separately (eligibility.py) and this function
    creates no training sample, gold label, dataset member or job."""
    why = (explanation or "").strip()
    if decision not in d.DECISIONS:
        raise ReviewError("invalid_decision", "Quyết định không hợp lệ.", 422)
    if decision != "APPROVE" and len(why) < 10:
        raise ReviewError("text_required", "Hãy ghi rõ lý do (ít nhất 10 ký tự).", 422)
    row = await _assigned(db, admin, submission_id)
    if row["status"] != "ADMIN_REVIEWING":
        raise ReviewError("wrong_state", "Bài này đã có quyết định, hoặc chưa được mở để xét duyệt.")
    if decision == "REQUEST_REVISION" and row["review_round"] >= d.MAX_REVIEW_ROUNDS:
        raise ReviewError("too_many_rounds", "Bài này đã được yêu cầu sửa quá nhiều lần. Hãy duyệt hoặc từ chối.")
    await db.execute(text("insert into speaking_review_decisions (submission_id, review_round, admin_id, decision, explanation) values (:s, :r, :a, :d, :e)"),
                     {"s": submission_id, "r": row["review_round"], "a": admin.id, "d": decision, "e": why or None})
    await _move(db, submission_id, d.DECISIONS[decision], actor_kind="admin", actor_id=admin.id, note=why or None)
    await db.commit()
    return d.DECISIONS[decision]


async def recover(db: AsyncSession, *, admin: User, submission_id: uuid.UUID) -> str:
    """Admin: repeat the step that failed (scoring or assignment)."""
    st = await db.scalar(text("select status from speaking_reviews where submission_id = :i"), {"i": submission_id})
    if st is None:
        raise ReviewError("not_found", "Không tìm thấy bài nộp.", 404)
    if st == "AI_FAILED":
        return await retry_ai(db, actor=admin, submission_id=submission_id)
    return await advance(db, submission_id) or st


# ------------------------------------------------------------------------------------------------ audio
async def audio_path(db: AsyncSession, *, user: User, submission_id: uuid.UUID) -> Path:
    """The original recording: its own Student, the Teacher it was routed to, or the designated Admin (the last two only while the Student's service-processing consent is in effect)."""
    r = (await db.execute(text("select d.student_id, d.teacher_id, s.audio_file_path from speaking_reviews d join speaking_submissions s on s.id = d.submission_id where d.submission_id = :i"),
                          {"i": submission_id})).first()
    role = user.role.value
    allowed = r is not None and ((role == "student" and r.student_id == user.id) or (role == "teacher" and r.teacher_id == user.id) or (role == "admin" and await is_designated(db, user)))
    if not allowed:
        raise ReviewError("not_found", "Không tìm thấy bài nộp.", 404)
    if role != "student":
        await _require_service_consent(db, r.student_id)
    if not r.audio_file_path or not storage_service.exists(r.audio_file_path):
        raise ReviewError("audio_missing", "Không tìm thấy file ghi âm.", 404)
    return storage_service.absolute_path(r.audio_file_path)
