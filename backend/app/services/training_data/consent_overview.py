"""Consent & labeling workflow (2026-12-14): the centralized, READ-ONLY view of both participation decisions (Admin only).

Student participation and Teacher participation are reported SIDE BY SIDE, never merged: they are different people, different texts and different
purposes (see `consent_states`). Sources of truth (append-only, nothing here writes):
  * Student -> `training_participation` (+ `training_submission_events` participation_* audit events from 2026-12-14)
  * Teacher -> `user_consents` consent_type `teacher_labeling` (+ `labeling_consent_*` audit events)
No e-mail, name, audio or transcript is returned by `summary`; `user_detail` is for one account the Admin already opened.
"""
from __future__ import annotations

import uuid

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.training_governance import SubmissionEvent, TrainingParticipation, UserConsent
from app.models.user import User
from app.services.training_data import consent_states as cst
from app.services.training_data import labeling_consent_service as lab
from app.services.training_data import participation_service as part
from app.services.training_data import policy_service as policies
from app.services.training_data.domain import DomainError


def _admin(user: User) -> None:
    if user.role.value != "admin":
        raise DomainError("forbidden", "requires role admin")


async def student_state(db: AsyncSession, user_id: uuid.UUID) -> dict:
    ready = await part.participation_ready(db)
    policy = await policies.current_policy(db, "student") if ready else None
    row = await part.latest(db, user_id) if ready else None
    state = cst.derive(row.status.value if row else None, row.policy_version if row else None, row.policy_text_sha256 if row else None,
                       policy.version if policy else None, policy.text_sha256 if policy else None)
    return {"audience": "student", "program": "Chương trình cải thiện AI TLearn", "ready": ready, "state": state,
            "effective": await part.effective(db, user_id) if row is not None else False,
            "program_open": policy is not None, "current_version": policy.version if policy else None,
            "decision_version": row.policy_version if row else None, "decision_source": row.source if row else None, "decision_at": row.created_at if row else None}


async def teacher_state(db: AsyncSession, user_id: uuid.UUID) -> dict:
    ready = await lab.ready(db)
    row = await lab._latest(db, user_id) if ready else None   # noqa: SLF001 -- same module family; read-only
    state = cst.derive(row.status if row else None, row.document_version if row else None, row.document_sha256 if row else None, lab.VERSION, lab.SHA256)
    return {"audience": "teacher", "program": "Chương trình gán nhãn dữ liệu AI", "ready": ready, "state": state,
            "effective": lab._is_effective(row),   # noqa: SLF001
            "program_open": ready, "current_version": lab.VERSION,
            "decision_version": row.document_version if row else None, "decision_source": row.source if row else None, "decision_at": row.created_at if row else None}


async def user_detail(db: AsyncSession, *, admin: User, user_id: uuid.UUID) -> dict:
    """One account: its role, the state of the decision that applies to that role, and the full append-only history + audit events."""
    _admin(admin)
    u = await db.get(User, user_id)
    if u is None:
        raise DomainError("not_found", "no such user")
    out: dict = {"user_id": str(u.id), "role": u.role.value, "student": None, "teacher": None, "history": [], "audit_events": []}
    if u.role.value == "student":
        out["student"] = await student_state(db, u.id)
        if await part.participation_ready(db):
            rows = (await db.scalars(select(TrainingParticipation).where(TrainingParticipation.user_id == u.id).order_by(TrainingParticipation.seq))).all()
            out["history"] = [{"audience": "student", "seq": r.seq, "decision": r.status.value, "policy_version": r.policy_version, "source": r.source, "at": r.created_at} for r in rows]
    if u.role.value == "teacher":
        out["teacher"] = await teacher_state(db, u.id)
        if await lab.ready(db):
            rows = (await db.scalars(select(UserConsent).where(UserConsent.user_id == u.id, UserConsent.consent_type == lab.CONSENT_TYPE).order_by(UserConsent.seq))).all()
            out["history"] = [{"audience": "teacher", "seq": r.seq, "decision": r.status, "policy_version": r.document_version, "source": r.source, "at": r.created_at} for r in rows]
    if await policies.governance_ready(db):
        ev = (await db.scalars(select(SubmissionEvent).where(
            SubmissionEvent.actor_user_id == u.id, SubmissionEvent.source_record_id.is_(None),
            SubmissionEvent.event_type.like("participation_%") | SubmissionEvent.event_type.like("labeling_consent_%")).order_by(SubmissionEvent.id))).all()
        out["audit_events"] = [{"id": e.id, "event": e.event_type, "actor_kind": e.actor_kind, "detail": e.detail, "at": e.created_at} for e in ev]
    return out


async def summary(db: AsyncSession, *, admin: User) -> dict:
    """Counts per state for each audience (latest decision per active account of that role). Counts only."""
    _admin(admin)
    out = {"student": {s: 0 for s in cst.STATES}, "teacher": {s: 0 for s in cst.STATES}}
    n_students = int(await db.scalar(text("select count(*) from users where role = 'student' and is_active")) or 0)
    n_teachers = int(await db.scalar(text("select count(*) from users where role = 'teacher' and is_active")) or 0)
    decided_s = decided_t = 0
    if await part.participation_ready(db):
        policy = await policies.current_policy(db, "student")
        rows = (await db.execute(text(
            "select distinct on (p.user_id) p.status::text, p.policy_version, p.policy_text_sha256 from training_participation p "
            "join users u on u.id = p.user_id where u.role = 'student' and u.is_active order by p.user_id, p.seq desc"))).all()
        for st, ver, sha in rows:
            out["student"][cst.derive(st, ver, sha, policy.version if policy else None, policy.text_sha256 if policy else None)] += 1
        decided_s = len(rows)
    if await lab.ready(db):
        rows = (await db.execute(text(
            "select distinct on (c.user_id) c.status, c.document_version, c.document_sha256 from user_consents c "
            "join users u on u.id = c.user_id where c.consent_type = 'teacher_labeling' and u.role = 'teacher' and u.is_active order by c.user_id, c.seq desc"))).all()
        for st, ver, sha in rows:
            out["teacher"][cst.derive(st, ver, sha, lab.VERSION, lab.SHA256)] += 1
        decided_t = len(rows)
    out["student"][cst.NOT_DECIDED] += max(n_students - decided_s, 0)
    out["teacher"][cst.NOT_DECIDED] += max(n_teachers - decided_t, 0)
    return out
