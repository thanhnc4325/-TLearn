"""Review stage of a Speaking submission. Independent of the Training Data flag on purpose (owner decision 2026-12-16): Speaking -> Teacher -> Admin must work while every dataset and training function is closed. Every status change is decided by the
backend; the client only opens, submits or decides. Nothing here creates a training sample, a gold label, a dataset member or a training job."""
import uuid
from collections.abc import Awaitable
from typing import Literal, TypeVar

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import Field
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.training_http import audio_response
from app.core.deps import require_active_role
from app.db.session import get_db
from app.models.enums import UserRole
from app.models.user import User
from app.schemas.common import CamelModel
from app.services.speaking_review import domain, service, views
from app.services.speaking_review.domain import ReviewError

router = APIRouter(tags=["speaking-review"])          # always mounted: TRAINING_DATA_API_ENABLED gates datasets, samples and training consent, never the review of a Speaking submission
STUDENT, TEACHER, ADMIN = "/speaking/submissions/{submission_id}", "/teacher/speaking-reviews", "/admin/speaking-reviews"
T = TypeVar("T")


class ReviewIn(CamelModel):
    content: float = Field(ge=0, le=40)
    grammar: float = Field(ge=0, le=25)
    vocabulary: float = Field(ge=0, le=20)
    fluency: float = Field(ge=0, le=15)
    labels: list[str] = Field(min_length=1, max_length=8)
    explanation: str = Field(min_length=10, max_length=4000)
    feedback: str = Field(min_length=10, max_length=4000)


class DecisionIn(CamelModel):
    decision: Literal["APPROVE", "REJECT", "REQUEST_REVISION"]
    explanation: str | None = Field(default=None, max_length=4000)


async def call(db: AsyncSession, coro: Awaitable[T]) -> T:
    try:
        return await coro
    except ReviewError as exc:
        await db.rollback()
        raise HTTPException(status_code=exc.status, detail={"code": exc.code, "message": exc.message}) from exc
    except DBAPIError as exc:                      # a database guard refused the step (e.g. two requests raced): nothing was changed
        await db.rollback()
        raise HTTPException(status_code=409, detail={"code": "refused", "message": "Thao tác không hợp lệ ở trạng thái hiện tại. Hãy tải lại trang."}) from exc


async def _ready(db: AsyncSession) -> None:
    if await service.current_config(db) is None:
        raise HTTPException(status_code=404, detail={"code": "feature_disabled", "message": "Việc chuyển bài Speaking cho Giáo viên chưa được cấu hình."})


async def _student(db: AsyncSession = Depends(get_db), user: User = Depends(require_active_role(UserRole.STUDENT))) -> User:
    await _ready(db)
    return user


async def _designated(db: AsyncSession, user: User) -> User:
    await _ready(db)
    if not await service.is_designated(db, user):
        raise HTTPException(status_code=403, detail={"code": "not_designated", "message": "Tài khoản này không phải người được chỉ định nhận bài Speaking."})
    return user


async def _teacher(db: AsyncSession = Depends(get_db), user: User = Depends(require_active_role(UserRole.TEACHER))) -> User:
    return await _designated(db, user)


async def _admin(db: AsyncSession = Depends(get_db), user: User = Depends(require_active_role(UserRole.ADMIN))) -> User:
    return await _designated(db, user)


# ------------------------------------------------------------------------------------------------ Student
@router.get(STUDENT + "/review")
async def my_submission(submission_id: uuid.UUID, db: AsyncSession = Depends(get_db), user: User = Depends(_student)) -> dict:
    return await call(db, views.student_detail(db, user, submission_id))


@router.get(STUDENT + "/audio")
async def my_audio(submission_id: uuid.UUID, db: AsyncSession = Depends(get_db), user: User = Depends(_student)) -> FileResponse:
    return audio_response(await call(db, service.audio_path(db, user=user, submission_id=submission_id)))


@router.post(STUDENT + "/retry-scoring")
async def retry(submission_id: uuid.UUID, db: AsyncSession = Depends(get_db), user: User = Depends(_student)) -> dict:
    return {"status": await call(db, service.retry_ai(db, actor=user, submission_id=submission_id))}


# ------------------------------------------------------------------------------------------------ designated Teacher
@router.get(TEACHER)
async def teacher_queue(db: AsyncSession = Depends(get_db), user: User = Depends(_teacher)) -> dict:
    return await views.teacher_queue(db, user)


@router.get(TEACHER + "/{submission_id}")
async def teacher_detail(submission_id: uuid.UUID, db: AsyncSession = Depends(get_db), user: User = Depends(_teacher)) -> dict:
    return await call(db, views.teacher_detail(db, user, submission_id))


@router.get(TEACHER + "/{submission_id}/audio")
async def teacher_audio(submission_id: uuid.UUID, db: AsyncSession = Depends(get_db), user: User = Depends(_teacher)) -> FileResponse:
    return audio_response(await call(db, service.audio_path(db, user=user, submission_id=submission_id)))


@router.post(TEACHER + "/{submission_id}/start")
async def teacher_start(submission_id: uuid.UUID, db: AsyncSession = Depends(get_db), user: User = Depends(_teacher)) -> dict:
    return {"status": await call(db, service.start_teacher_review(db, teacher=user, submission_id=submission_id))}


@router.post(TEACHER + "/{submission_id}/assessment")
async def teacher_review(submission_id: uuid.UUID, body: ReviewIn, db: AsyncSession = Depends(get_db), user: User = Depends(_teacher)) -> dict:
    status = await call(db, service.submit_teacher_review(db, teacher=user, submission_id=submission_id, scores={k: getattr(body, k) for k in domain.RUBRIC}, labels=body.labels,
                                                          explanation=body.explanation, feedback=body.feedback))
    return {"status": status}


# ------------------------------------------------------------------------------------------------ designated Admin
@router.get(ADMIN + "/overview")
async def admin_overview(db: AsyncSession = Depends(get_db), user: User = Depends(_admin)) -> dict:
    return await views.overview(db)


@router.get(ADMIN)
async def admin_list(group: str | None = Query(None, max_length=32), page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100, alias="pageSize"), db: AsyncSession = Depends(get_db),
                     user: User = Depends(_admin)) -> dict:
    return await call(db, views.admin_list(db, group=group, page=page, page_size=page_size))


@router.get(ADMIN + "/{submission_id}")
async def admin_detail(submission_id: uuid.UUID, db: AsyncSession = Depends(get_db), user: User = Depends(_admin)) -> dict:
    return await call(db, views.admin_detail(db, submission_id))


@router.get(ADMIN + "/{submission_id}/audio")
async def admin_audio(submission_id: uuid.UUID, db: AsyncSession = Depends(get_db), user: User = Depends(_admin)) -> FileResponse:
    return audio_response(await call(db, service.audio_path(db, user=user, submission_id=submission_id)))


@router.post(ADMIN + "/{submission_id}/start")
async def admin_start(submission_id: uuid.UUID, db: AsyncSession = Depends(get_db), user: User = Depends(_admin)) -> dict:
    return {"status": await call(db, service.start_admin_review(db, admin=user, submission_id=submission_id))}


@router.post(ADMIN + "/{submission_id}/decision")
async def admin_decision(submission_id: uuid.UUID, body: DecisionIn, db: AsyncSession = Depends(get_db), user: User = Depends(_admin)) -> dict:
    return {"status": await call(db, service.decide(db, admin=user, submission_id=submission_id, decision=body.decision, explanation=body.explanation))}


@router.post(ADMIN + "/{submission_id}/recover")
async def admin_recover(submission_id: uuid.UUID, db: AsyncSession = Depends(get_db), user: User = Depends(_admin)) -> dict:
    return {"status": await call(db, service.recover(db, admin=user, submission_id=submission_id))}
