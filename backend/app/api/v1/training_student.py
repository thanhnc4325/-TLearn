"""Student training-consent API (FEATURE-FLAGGED, default OFF -- see router.py).

Consent is per recording and given only by its owner. Granting is refused until the owner-approved
policy version is deployed; withdrawing is always allowed. Refusing/ignoring consent changes nothing
about ordinary Speaking Practice.
"""

import uuid

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.training_http import call
from app.core.deps import require_active_role
from app.db.session import get_db
from app.models.enums import UserRole
from app.models.user import User
from app.schemas.training_data import ConsentRequest, ParticipationDeclineRequest, ParticipationRequest
from app.services.training_data import participation_service as participation
from app.services.training_data import student_consent_service as consent

router = APIRouter(prefix="/speaking/submissions/{submission_id}/training-consent", tags=["training-consent"])


def _student():  # noqa: ANN202
    return Depends(require_active_role(UserRole.STUDENT))


def _out(d: dict) -> dict:
    return {**d, "submission_id": str(d["submission_id"])}


participation_router = APIRouter(prefix="/speaking/training-participation", tags=["training-participation"])


@participation_router.get("")
async def my_participation(student: User = _student(), db: AsyncSession = Depends(get_db)) -> dict:
    """The student's standing decision, the approved policy shown to them and whether the first-login dialog is due. Own data only."""
    return await call(db, participation.status(db, user=student))


@participation_router.get("/history")
async def participation_history(student: User = _student(), db: AsyncSession = Depends(get_db)) -> list[dict]:
    return await call(db, participation.history(db, user=student))


@participation_router.put("")
async def grant_participation(payload: ParticipationRequest, student: User = _student(), db: AsyncSession = Depends(get_db)) -> dict:
    return await call(db, participation.grant(db, user=student, acknowledged=payload.acknowledged, policy_version=payload.policy_version,
                                              policy_sha256=payload.policy_sha256, source=payload.source))


@participation_router.post("/decline")
async def decline_participation(payload: ParticipationDeclineRequest | None = None, student: User = _student(), db: AsyncSession = Depends(get_db)) -> dict:
    """"Không chấp nhận": explicit, append-only. Speaking Practice and AI scoring are unaffected."""
    return await call(db, participation.decline(db, user=student, source=(payload.source if payload else "first_login")))


@participation_router.delete("")
async def withdraw_participation(student: User = _student(), db: AsyncSession = Depends(get_db)) -> dict:
    """Stops new submissions immediately and withdraws the consent of the student's existing recordings (locked datasets are flagged for replacement, never edited)."""
    return await call(db, participation.withdraw(db, user=student))


overview_router = APIRouter(prefix="/speaking/training-consents", tags=["training-consent"])


@overview_router.get("")
async def my_recordings(limit: int = 50, offset: int = 0, student: User = _student(), db: AsyncSession = Depends(get_db)) -> list[dict]:
    rows = await call(db, consent.list_recordings(db, user=student, limit=limit, offset=offset))
    return [{**r, "submission_id": str(r["submission_id"])} for r in rows]


@router.get("/history")
async def consent_history(submission_id: uuid.UUID, student: User = _student(), db: AsyncSession = Depends(get_db)) -> list[dict]:
    return await call(db, consent.history(db, user=student, submission_id=submission_id))


@router.get("")
async def get_consent(submission_id: uuid.UUID, student: User = _student(), db: AsyncSession = Depends(get_db)) -> dict:
    return _out(await call(db, consent.status(db, user=student, submission_id=submission_id)))


@router.put("")
async def grant_consent(submission_id: uuid.UUID, payload: ConsentRequest, student: User = _student(),
                        db: AsyncSession = Depends(get_db)) -> dict:
    return _out(await call(db, consent.grant(db, user=student, submission_id=submission_id, acknowledged=payload.acknowledged,
                                             policy_version=payload.policy_version, policy_sha256=payload.policy_sha256)))


@router.post("/decline")
async def decline_consent(submission_id: uuid.UUID, student: User = _student(), db: AsyncSession = Depends(get_db)) -> dict:
    """"Không, cảm ơn": an explicit append-only decline. It changes nothing about Speaking Practice, scoring or history."""
    return _out(await call(db, consent.decline(db, user=student, submission_id=submission_id)))


@router.delete("")
async def withdraw_consent(submission_id: uuid.UUID, student: User = _student(), db: AsyncSession = Depends(get_db)) -> dict:
    return _out(await call(db, consent.withdraw(db, user=student, submission_id=submission_id)))
