"""Teacher Training Tasks service (DS-3). Source B: ADMIN-assigned task -> teacher recording ->
(teacher review) -> admin approval. Kept separate from Student Training Data: its own tables,
its own samples (source_type=TEACHER, owner = the assigned teacher), no student data involved.

Review/approval of the resulting samples reuses `training_data.service` (save_revision,
teacher_submit, admin_decide) so both human sources follow identical rules.
"""

import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import (
    TeacherAssignmentStatus,
    TeacherTaskKind,
    TeacherTaskStatus,
    TrainingSampleStatus,
    TrainingSourceType,
    TrainingTaskType,
)
from app.models.teacher_tasks import TeacherTrainingAssignment, TeacherTrainingRecording, TeacherTrainingTask
from app.models.training_data import TrainingSample
from app.models.user import User
from app.services.training_data import domain
from app.services.training_data.domain import DomainError
from app.services.training_data.service import compute_original_sha256

TS = TeacherTaskStatus
KINDS_NEEDING_REFERENCE = {TeacherTaskKind.WORD, TeacherTaskKind.SENTENCE, TeacherTaskKind.DIALOGUE,
                           TeacherTaskKind.PASSAGE, TeacherTaskKind.PRONUNCIATION}


def _need_admin(u: User) -> None:
    if u.role.value != "admin":
        raise DomainError("forbidden", "requires role admin")


def _need_teacher(u: User) -> None:
    if u.role.value != "teacher":
        raise DomainError("forbidden", "requires role teacher")


async def create_task(
    db: AsyncSession, *, admin: User, title: str, instructions: str, task_kind: TeacherTaskKind, language: str,
    training_task_type: TrainingTaskType, required_recordings: int, reference_text: str | None = None,
    difficulty: str | None = None, evaluation_requirements: str | None = None, deadline: datetime | None = None,
) -> TeacherTrainingTask:
    _need_admin(admin)
    if not title.strip() or not instructions.strip() or not language.strip():
        raise DomainError("fields_required", "title, instructions and language are required")
    if not 1 <= required_recordings <= 500:
        raise DomainError("bad_recording_count", "required_recordings must be between 1 and 500")
    if task_kind in KINDS_NEEDING_REFERENCE and not (reference_text and reference_text.strip()):
        raise DomainError("reference_text_required", f"a '{task_kind.value}' task needs the required text")
    if training_task_type == TrainingTaskType.PRONUNCIATION and not (reference_text and reference_text.strip()):
        raise DomainError("reference_text_required", "pronunciation tasks need reference text")
    if deadline is not None and deadline <= datetime.now(UTC):
        raise DomainError("deadline_in_past", "the deadline must be in the future")
    task = TeacherTrainingTask(
        title=title.strip(), instructions=instructions.strip(), task_kind=task_kind, language=language.strip(),
        training_task_type=training_task_type, required_recordings=required_recordings,
        reference_text=reference_text, difficulty=difficulty, evaluation_requirements=evaluation_requirements,
        deadline=deadline, status=TS.DRAFT, created_by=admin.id,
    )
    db.add(task)
    await db.commit()
    return task


async def assign_teachers(db: AsyncSession, *, admin: User, task_id: uuid.UUID, teachers: list[User],
                          group_label: str | None = None) -> list[TeacherTrainingAssignment]:
    """Assigns one or many teachers (a 'group' is just a label on the individual assignments).
    Re-assigning a withdrawn teacher re-activates the same assignment (history is kept)."""
    _need_admin(admin)
    task = await db.get(TeacherTrainingTask, task_id)
    if task is None:
        raise DomainError("not_found", "task not found")
    if task.status not in (TS.DRAFT, TS.PUBLISHED):
        raise DomainError("bad_state", f"cannot assign a {task.status.value} task")
    out = []
    for t in teachers:
        if t.role.value != "teacher" or not t.is_active:
            raise DomainError("not_a_teacher", "only active users with the teacher role can be assigned")
        row = await db.scalar(select(TeacherTrainingAssignment).where(
            TeacherTrainingAssignment.task_id == task_id, TeacherTrainingAssignment.teacher_user_id == t.id))
        if row is None:
            row = TeacherTrainingAssignment(task_id=task_id, teacher_user_id=t.id, group_label=group_label,
                                            status=TeacherAssignmentStatus.ASSIGNED, assigned_by=admin.id)
            db.add(row)
        else:
            row.status = TeacherAssignmentStatus.ASSIGNED
            row.group_label = group_label or row.group_label
        out.append(row)
    await db.commit()
    return out


async def withdraw_assignment(db: AsyncSession, *, admin: User, task_id: uuid.UUID, teacher_id: uuid.UUID) -> None:
    _need_admin(admin)
    row = await db.scalar(select(TeacherTrainingAssignment).where(
        TeacherTrainingAssignment.task_id == task_id, TeacherTrainingAssignment.teacher_user_id == teacher_id))
    if row is None:
        raise DomainError("not_found", "assignment not found")
    row.status = TeacherAssignmentStatus.WITHDRAWN
    await db.commit()


async def _set_status(db: AsyncSession, admin: User, task_id: uuid.UUID, to: TeacherTaskStatus) -> TeacherTrainingTask:
    _need_admin(admin)
    task = await db.scalar(select(TeacherTrainingTask).where(TeacherTrainingTask.id == task_id).with_for_update())
    if task is None:
        raise DomainError("not_found", "task not found")
    allowed = {(TS.DRAFT, TS.PUBLISHED), (TS.DRAFT, TS.CANCELLED), (TS.PUBLISHED, TS.CLOSED), (TS.PUBLISHED, TS.CANCELLED)}
    if (task.status, to) not in allowed:
        raise DomainError("transition_forbidden", f"{task.status.value} -> {to.value} is not allowed")
    if to == TS.PUBLISHED:
        n = await db.scalar(select(func.count()).select_from(TeacherTrainingAssignment).where(
            TeacherTrainingAssignment.task_id == task_id,
            TeacherTrainingAssignment.status == TeacherAssignmentStatus.ASSIGNED))
        if not n:
            raise DomainError("no_assignees", "assign at least one teacher before publishing")
        task.published_at = datetime.now(UTC)
    task.status = to
    await db.commit()
    return task


async def publish_task(db, *, admin, task_id):  # noqa: ANN001
    return await _set_status(db, admin, task_id, TS.PUBLISHED)


async def close_task(db, *, admin, task_id):  # noqa: ANN001
    return await _set_status(db, admin, task_id, TS.CLOSED)


async def cancel_task(db, *, admin, task_id):  # noqa: ANN001
    return await _set_status(db, admin, task_id, TS.CANCELLED)


async def _assignment_for(db: AsyncSession, teacher: User, task_id: uuid.UUID) -> tuple[TeacherTrainingAssignment, TeacherTrainingTask]:
    """Ownership check: a teacher only ever reaches tasks assigned to THEM."""
    a = await db.scalar(select(TeacherTrainingAssignment).where(
        TeacherTrainingAssignment.task_id == task_id, TeacherTrainingAssignment.teacher_user_id == teacher.id,
        TeacherTrainingAssignment.status == TeacherAssignmentStatus.ASSIGNED))
    if a is None:
        raise DomainError("not_assigned", "this task is not assigned to you")
    return a, await db.get(TeacherTrainingTask, task_id)


async def list_tasks_for_teacher(db: AsyncSession, *, teacher: User) -> list[dict]:
    _need_teacher(teacher)
    rows = (await db.execute(
        select(TeacherTrainingTask, TeacherTrainingAssignment)
        .join(TeacherTrainingAssignment, TeacherTrainingAssignment.task_id == TeacherTrainingTask.id)
        .where(TeacherTrainingAssignment.teacher_user_id == teacher.id,
               TeacherTrainingAssignment.status == TeacherAssignmentStatus.ASSIGNED,
               TeacherTrainingTask.status.in_([TS.PUBLISHED, TS.CLOSED]))
        .order_by(TeacherTrainingTask.created_at.desc())
    )).all()
    out = []
    for task, a in rows:
        done = await db.scalar(select(func.count()).select_from(TeacherTrainingRecording).where(TeacherTrainingRecording.assignment_id == a.id))
        out.append({"task_id": task.id, "title": task.title, "kind": task.task_kind.value, "status": task.status.value,
                    "deadline": task.deadline, "required": task.required_recordings, "recorded": int(done or 0)})
    return out


async def get_task_for_teacher(db: AsyncSession, *, teacher: User, task_id: uuid.UUID) -> TeacherTrainingTask:
    _need_teacher(teacher)
    _, task = await _assignment_for(db, teacher, task_id)
    return task


async def submit_recording(
    db: AsyncSession, *, teacher: User, task_id: uuid.UUID, audio_ref: str, audio_sha256: str,
    original_transcript: str | None, original_transcript_words: list | None = None, ai_evaluation: dict | None = None,
    ai_model_snapshot: dict | None = None,
) -> TeacherTrainingRecording:
    """One transaction: the sample (TEACHER source, owner = the teacher, originals immutable) and
    its recording link. Speech processing (Vosk / AI evaluation) is done by the caller beforehand and
    passed in as the immutable originals; this function never fabricates a transcript or a score."""
    _need_teacher(teacher)
    from app.services.training_data.staff_consent_service import require_effective

    await require_effective(db, teacher)   # Master 4.2 (D10): a recording for training needs the teacher's own explicit staff consent
    a, task = await _assignment_for(db, teacher, task_id)
    if task.status != TS.PUBLISHED:
        raise DomainError("task_not_open", f"task is {task.status.value}")
    if task.deadline is not None and datetime.now(UTC) > task.deadline:
        raise DomainError("deadline_passed", "the task deadline has passed")
    n = int(await db.scalar(select(func.count()).select_from(TeacherTrainingRecording).where(TeacherTrainingRecording.assignment_id == a.id)) or 0)
    if n >= task.required_recordings:
        raise DomainError("quota_reached", "the required number of recordings was already submitted")
    rec_id = uuid.uuid4()
    context = {"task": {"task_id": str(task.id), "kind": task.task_kind.value, "title": task.title},
               "reference_text": task.reference_text}
    context = {k: v for k, v in context.items() if v}
    sample = TrainingSample(
        source_type=TrainingSourceType.TEACHER, task_type=task.training_task_type, source_record_id=rec_id,
        owner_user_id=teacher.id, source_group=f"teacher:{teacher.id}", language=task.language,
        difficulty=task.difficulty, audio_ref=audio_ref, audio_sha256=audio_sha256,
        original_transcript=original_transcript, original_transcript_words=original_transcript_words,
        ai_evaluation=ai_evaluation, ai_model_snapshot=ai_model_snapshot, context=context,
        original_sha256=compute_original_sha256(audio_sha256=audio_sha256, transcript=original_transcript,
                                                words=original_transcript_words, ai_evaluation=ai_evaluation,
                                                context=context),
        status=domain.INITIAL_STATUS[TrainingSourceType.TEACHER],
    )
    db.add(sample)
    await db.flush()
    rec = TeacherTrainingRecording(id=rec_id, assignment_id=a.id, recording_no=n + 1, sample_id=sample.id)
    db.add(rec)
    await db.commit()
    return rec


async def task_progress(db: AsyncSession, *, admin: User, task_id: uuid.UUID) -> dict:
    """Admin view: per-teacher counts of recorded / submitted-to-admin / approved samples."""
    _need_admin(admin)
    task = await db.get(TeacherTrainingTask, task_id)
    if task is None:
        raise DomainError("not_found", "task not found")
    assigns = (await db.scalars(select(TeacherTrainingAssignment).where(TeacherTrainingAssignment.task_id == task_id))).all()
    per_teacher = []
    for a in assigns:
        statuses = (await db.scalars(
            select(TrainingSample.status).join(TeacherTrainingRecording, TeacherTrainingRecording.sample_id == TrainingSample.id)
            .where(TeacherTrainingRecording.assignment_id == a.id))).all()
        per_teacher.append({
            "teacher_id": str(a.teacher_user_id), "assignment": a.status.value, "group": a.group_label,
            "recorded": len(statuses), "required": task.required_recordings,
            "pending_teacher_review": sum(1 for s in statuses if s == TrainingSampleStatus.PENDING_TEACHER_REVIEW),
            "pending_admin": sum(1 for s in statuses if s == TrainingSampleStatus.PENDING_ADMIN),
            "approved": sum(1 for s in statuses if s == TrainingSampleStatus.APPROVED),
            "rejected": sum(1 for s in statuses if s == TrainingSampleStatus.REJECTED),
            "complete": len(statuses) >= task.required_recordings,
        })
    return {"task_id": str(task.id), "title": task.title, "status": task.status.value,
            "deadline": task.deadline, "teachers": per_teacher}


# ---- audio upload (HTTP layer) ----------------------------------------------------------------------

RECORDING_EXTENSIONS = frozenset({"wav", "webm", "ogg", "mp3", "flac"})
MAX_RECORDING_SECONDS = 300.0


async def submit_recording_upload(
    db: AsyncSession, *, teacher: User, task_id: uuid.UUID, filename: str, data: bytes, max_bytes: int,
    storage_root,  # noqa: ANN001 -- pathlib.Path of the training root
) -> TeacherTrainingRecording:
    """Validate an uploaded recording, normalise it to 16 kHz mono WAV with the project's existing
    ffmpeg pipeline, store it under the training root and register it. Everything cheap to check
    (assignment, task state, deadline, quota) is checked BEFORE the audio work. The Vosk transcript
    and AI evaluation are NOT produced here (the worker pipeline is not wired to this source), so
    the sample is created with original_transcript=NULL: the teacher supplies the verified
    transcript during review; nothing is fabricated."""
    import asyncio
    import hashlib
    import os
    from pathlib import Path

    from app.services.speaking.audio_processing import (
        AudioProcessingError,
        normalize_to_wav,
        validate_normalized_audio,
        wav_duration_seconds,
    )

    _need_teacher(teacher)
    from app.services.training_data.staff_consent_service import require_effective

    await require_effective(db, teacher)   # Master 4.2 (D10): a recording for training needs the teacher's own explicit staff consent
    a, task = await _assignment_for(db, teacher, task_id)
    if task.status != TS.PUBLISHED:
        raise DomainError("task_not_open", f"task is {task.status.value}")
    if task.deadline is not None and datetime.now(UTC) > task.deadline:
        raise DomainError("deadline_passed", "the task deadline has passed")
    n = int(await db.scalar(select(func.count()).select_from(TeacherTrainingRecording).where(
        TeacherTrainingRecording.assignment_id == a.id)) or 0)
    if n >= task.required_recordings:
        raise DomainError("quota_reached", "the required number of recordings was already submitted")

    ext = (filename.rsplit(".", 1)[-1].lower() if "." in (filename or "") else "")
    if ext not in RECORDING_EXTENSIONS:
        raise DomainError("unsupported_type", "supported recordings: WAV, WebM, OGG, MP3, FLAC")
    if not data:
        raise DomainError("empty_upload", "the uploaded file is empty")
    if len(data) > max_bytes:
        raise DomainError("too_large", f"recording exceeds {max_bytes // (1024 * 1024)} MB")
    try:
        wav = await normalize_to_wav(data)
        validate_normalized_audio(wav)
        duration = wav_duration_seconds(wav)
    except AudioProcessingError as exc:
        raise DomainError("audio_invalid", str(exc)) from exc
    if duration > MAX_RECORDING_SECONDS:
        raise DomainError("too_long", f"recording longer than {int(MAX_RECORDING_SECONDS)} s")

    rel = f"teacher/{teacher.id}/{uuid.uuid4()}.wav"
    target = Path(storage_root) / rel
    await asyncio.to_thread(lambda: (target.parent.mkdir(parents=True, exist_ok=True), target.write_bytes(wav)))
    try:
        return await submit_recording(db, teacher=teacher, task_id=task_id, audio_ref=rel,
                                      audio_sha256=hashlib.sha256(wav).hexdigest(), original_transcript=None)
    except BaseException:
        await db.rollback()
        try:
            os.unlink(target)
        except FileNotFoundError:
            pass
        raise
