"""Synthetic gold-label workflow API (Round 7; FEATURE-FLAGGED `SYNTHETIC_GOLD_ENABLED`, default OFF). Developer-made TTS recordings only; datasets are `synthetic_research`.
Teachers see level / topic / reference transcript / audio only: never the design intent, a peer's scores before their own submission, or any model output."""
import uuid

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.training_http import audio_response, call
from app.core.deps import require_active_role
from app.db.session import get_db
from app.models.enums import UserRole
from app.models.synthetic_gold import SyntheticGoldItem
from app.models.user import User
from app.services import synthetic_gold_service as svc
from app.services.training_data.domain import DomainError

teacher_router = APIRouter(prefix="/teacher/synthetic-gold", tags=["synthetic-gold-teacher"])
admin_router = APIRouter(prefix="/admin/synthetic-gold", tags=["synthetic-gold-admin"])


def _teacher():  # noqa: ANN202
    return Depends(require_active_role(UserRole.TEACHER))


def _admin():  # noqa: ANN202
    return Depends(require_active_role(UserRole.ADMIN))


class ScoresIn(BaseModel):
    scores: dict[str, float]
    comment: str | None = Field(default=None, max_length=2000)


class AdjudicationIn(ScoresIn):
    reason: str = Field(min_length=1, max_length=2000)


class DecisionIn(BaseModel):
    decision: str
    reason: str | None = Field(default=None, max_length=2000)


class VersionIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)


class MembersIn(BaseModel):
    item_ids: list[uuid.UUID] = Field(min_length=1, max_length=500)


class AttestIn(BaseModel):
    user_id: uuid.UUID
    kind: str = Field(pattern="^(human_teacher|human_admin|scripted_demo|rejected)$")
    note: str = Field(min_length=1, max_length=2000)


class SkipIn(BaseModel):
    reason: str = Field(min_length=1, max_length=2000)


class AssignIn(BaseModel):
    item_ids: list[uuid.UUID] = Field(min_length=1, max_length=500)
    teacher_id: uuid.UUID
    action: str = Field(pattern="^(assign|unassign)$")
    note: str | None = Field(default=None, max_length=1000)


class PlanIn(BaseModel):
    teacher_ids: list[uuid.UUID] = Field(min_length=2, max_length=50)
    apply: bool = False


class LockIn(BaseModel):
    train: float = 0.6
    validation: float = 0.2
    test: float = 0.2
    seed: int | None = None


# ---------------------------------------------------------------- teacher
@teacher_router.get("/queue")
async def queue(teacher: User = _teacher(), db: AsyncSession = Depends(get_db)) -> list[dict]:
    return await call(db, svc.queue(db, teacher))


@teacher_router.get("/me")
async def me(teacher: User = _teacher(), db: AsyncSession = Depends(get_db)) -> dict:
    return await call(db, svc.me(db, teacher))


@teacher_router.post("/guide/acknowledge", status_code=201)
async def acknowledge(teacher: User = _teacher(), db: AsyncSession = Depends(get_db)) -> dict:
    return await call(db, svc.acknowledge_guide(db, teacher))


@teacher_router.post("/items/{item_id}/cannot-assess", status_code=201)
async def cannot_assess(item_id: uuid.UUID, body: SkipIn, teacher: User = _teacher(), db: AsyncSession = Depends(get_db)) -> dict:
    return await _or_404(db, svc.skip_item(db, teacher, item_id, body.reason))


@teacher_router.get("/adjudication-queue")
async def adjudication_queue(teacher: User = _teacher(), db: AsyncSession = Depends(get_db)) -> list[dict]:
    return await call(db, svc.adjudication_queue(db, teacher))


@teacher_router.get("/items/{item_id}")
async def get_item(item_id: uuid.UUID, teacher: User = _teacher(), db: AsyncSession = Depends(get_db)) -> dict:
    return await _or_404(db, svc.get_for_teacher(db, teacher, item_id))


@teacher_router.get("/items/{item_id}/audio")
async def get_audio(item_id: uuid.UUID, teacher: User = _teacher(), db: AsyncSession = Depends(get_db)):  # noqa: ANN201
    await _or_404(db, svc.get_for_teacher(db, teacher, item_id))
    item = await db.get(SyntheticGoldItem, item_id)
    try:
        return audio_response(svc.audio_path(item))
    except DomainError as exc:
        raise HTTPException(status_code=404, detail="Không tìm thấy mục.") from exc


@teacher_router.post("/items/{item_id}/annotations", status_code=201)
async def annotate(item_id: uuid.UUID, body: ScoresIn, teacher: User = _teacher(), db: AsyncSession = Depends(get_db)) -> dict:
    await _or_404(db, svc.get_for_teacher(db, teacher, item_id))
    return await call(db, svc.annotate(db, teacher, item_id, body.scores, body.comment))


@teacher_router.post("/items/{item_id}/adjudication", status_code=201)
async def adjudicate_teacher(item_id: uuid.UUID, body: AdjudicationIn, teacher: User = _teacher(), db: AsyncSession = Depends(get_db)) -> dict:
    return await call(db, svc.annotate(db, teacher, item_id, body.scores, body.comment, adjudicate=True, reason=body.reason))


async def _or_404(db: AsyncSession, coro):  # noqa: ANN001, ANN202
    try:
        return await coro
    except DomainError as exc:
        if exc.code == "not_found":
            raise HTTPException(status_code=404, detail="Không tìm thấy mục.") from exc
        return await call(db, _raise(exc))


async def _raise(exc: DomainError):  # noqa: ANN202
    raise exc


# ---------------------------------------------------------------- admin
@admin_router.post("/items", status_code=201)
async def create_item(batch: str = Form(...), cefr_level: str = Form(...), topic: str = Form(...), script_group: str = Form(...), reference_transcript: str = Form(...),
                      voice: str = Form(...), design_intent: str = Form("{}"), audio: UploadFile = File(...), admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    import json

    try:
        intent = json.loads(design_intent)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="design_intent must be JSON") from exc
    data = await audio.read(svc.MAX_AUDIO + 1)
    it = await call(db, svc.create_item(db, admin=admin, batch=batch, cefr_level=cefr_level, topic=topic, script_group=script_group, reference_transcript=reference_transcript,
                                        voice=voice, design_intent=intent, audio=data))
    return {"id": str(it.id), "audio_sha256": it.audio_sha256}


@admin_router.get("/items")
async def admin_items(admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> list[dict]:
    return await call(db, svc.admin_items(db, admin))


@admin_router.get("/adjudication-queue")
async def admin_adjudication_queue(admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> list[dict]:
    return await call(db, svc.adjudication_queue(db, admin))


@admin_router.post("/items/{item_id}/adjudication", status_code=201)
async def adjudicate_admin(item_id: uuid.UUID, body: AdjudicationIn, admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    return await call(db, svc.annotate(db, admin, item_id, body.scores, body.comment, adjudicate=True, reason=body.reason))


@admin_router.post("/items/{item_id}/decision")
async def decide(item_id: uuid.UUID, body: DecisionIn, admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    return await call(db, svc.decide(db, admin, item_id, body.decision, body.reason))


@admin_router.get("/coverage")
async def coverage(admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    return await call(db, svc.coverage(db, admin))


@admin_router.get("/dataset-versions")
async def versions(admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> list[dict]:
    return await call(db, svc.versions(db, admin))


@admin_router.post("/dataset-versions", status_code=201)
async def create_version(body: VersionIn, admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    v = await call(db, svc.create_version(db, admin, body.name))
    return {"id": str(v.id), "name": v.name, "version_no": v.version_no, "status": v.status, "label_kind": v.label_kind}


@admin_router.post("/dataset-versions/{version_id}/members")
async def add_members(version_id: uuid.UUID, body: MembersIn, admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    return await call(db, svc.add_members(db, admin, version_id, body.item_ids))


@admin_router.post("/dataset-versions/{version_id}/lock")
async def lock(version_id: uuid.UUID, body: LockIn, admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    return await call(db, svc.lock_version(db, admin, version_id, {"train": body.train, "validation": body.validation, "test": body.test}, body.seed))


# ---- governance (Round 8): human vs scripted attestation, progress / agreement, readiness, audit
@admin_router.get("/annotators")
async def annotators(admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> list[dict]:
    return await call(db, svc.annotators(db, admin))


@admin_router.get("/dataset-versions/{version_id}/export")
async def export_version(version_id: uuid.UUID, admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    return await call(db, svc.export_version(db, admin, version_id))


@admin_router.get("/teachers")
async def teachers(admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> list[dict]:
    return await call(db, svc.teachers(db, admin))


@admin_router.get("/annotators/{user_id}/history")
async def annotator_history(user_id: uuid.UUID, admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> list[dict]:
    return await call(db, svc.annotator_history(db, admin, user_id))


@admin_router.post("/annotators/attest", status_code=201)
async def attest(body: AttestIn, admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    return await call(db, svc.attest_annotator(db, admin, body.user_id, body.kind, body.note))


@admin_router.get("/progress")
async def progress(admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    return await call(db, svc.progress(db, admin))


@admin_router.get("/readiness")
async def readiness(admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    return await call(db, svc.readiness(db, admin))


@admin_router.get("/audit")
async def audit(limit: int = 100, admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> list[dict]:
    return await call(db, svc.audit_log(db, admin, limit))


@admin_router.post("/assignments")
async def assign(body: AssignIn, admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    return await call(db, svc.assign(db, admin, body.item_ids, body.teacher_id, body.action, body.note))


@admin_router.post("/assignments/plan")
async def plan(body: PlanIn, admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    return await call(db, svc.plan_assignments(db, admin, body.teacher_ids, apply=body.apply))


@admin_router.get("/funnel")
async def funnel(admin: User = _admin(), db: AsyncSession = Depends(get_db)) -> dict:
    return await call(db, svc.funnel(db, admin))
