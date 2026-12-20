import uuid

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from fastapi.responses import Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_current_active_user, require_active_role
from app.db.session import get_db
from app.models.course import Course
from app.models.enums import SlideDeckStatus, UserRole
from app.models.lesson import SlideDeck, SlidePage
from app.models.user import User
from app.schemas.analytics import ProgressOut
from app.schemas.lesson import (
    LessonCreate,
    LessonOut,
    LessonSummaryOut,
    LessonUpdate,
    SlideDeckStatusOut,
    SlideFeedbackRequest,
    StudentNoteOut,
    StudentNoteUpsert,
    TeacherNoteOut,
    TeacherNoteUpsert,
)
from app.schemas.annotation import AnnotationClear, AnnotationCreate, AnnotationUpdate
from app.services import annotation_service, lesson_service, progress_service, slide_upload_service
from app.services.storage_service import storage_service

router = APIRouter(tags=["lessons"])


@router.get("/courses/{course_id}/lessons", response_model=list[LessonSummaryOut])
async def list_lessons(
    course_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> list[LessonSummaryOut]:
    return await lesson_service.list_lessons(db, course_id=course_id, user=current_user)


@router.post("/courses/{course_id}/lessons", response_model=LessonSummaryOut)
async def create_lesson(
    course_id: uuid.UUID,
    payload: LessonCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_active_role(UserRole.TEACHER, UserRole.ADMIN)),
) -> LessonSummaryOut:
    return await lesson_service.create_lesson(
        db, course_id=course_id, user=current_user, payload=payload
    )


@router.get("/lessons/{lesson_id}", response_model=LessonOut)
async def get_lesson(
    lesson_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> LessonOut:
    return await lesson_service.get_lesson_detail(db, lesson_id=lesson_id, user=current_user)


@router.patch("/lessons/{lesson_id}", response_model=LessonSummaryOut)
async def update_lesson(
    lesson_id: uuid.UUID,
    payload: LessonUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_active_role(UserRole.TEACHER, UserRole.ADMIN)),
) -> LessonSummaryOut:
    return await lesson_service.update_lesson(
        db, lesson_id=lesson_id, user=current_user, payload=payload
    )


@router.post("/lessons/{lesson_id}/feedback")
async def submit_slide_feedback(
    lesson_id: uuid.UUID,
    payload: SlideFeedbackRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> dict[str, bool]:
    await lesson_service.assert_can_view_lesson_id(db, lesson_id=lesson_id, user=current_user)
    await lesson_service.set_slide_feedback(
        db,
        lesson_id=lesson_id,
        user=current_user,
        page_number=payload.page_number,
        feedback=payload.feedback,
    )
    return {"success": True}


@router.put("/lessons/{lesson_id}/slides/{page_number}/teacher-note", response_model=TeacherNoteOut)
async def upsert_teacher_note(
    lesson_id: uuid.UUID,
    page_number: int,
    payload: TeacherNoteUpsert,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_active_role(UserRole.TEACHER, UserRole.ADMIN)),
) -> TeacherNoteOut:
    return await lesson_service.upsert_teacher_note(
        db, lesson_id=lesson_id, page_number=page_number, user=current_user, payload=payload
    )


@router.put("/lessons/{lesson_id}/slides/{page_number}/student-note", response_model=StudentNoteOut)
async def upsert_student_note(
    lesson_id: uuid.UUID,
    page_number: int,
    payload: StudentNoteUpsert,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_active_role(UserRole.STUDENT)),
) -> StudentNoteOut:
    return await lesson_service.upsert_student_note(
        db, lesson_id=lesson_id, page_number=page_number, user=current_user, payload=payload
    )


@router.post("/lessons/{lesson_id}/complete", response_model=ProgressOut)
async def complete_lesson(
    lesson_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_active_role(UserRole.STUDENT)),
) -> ProgressOut:
    try:
        progress = await progress_service.mark_completed(db, user=current_user, lesson_id=lesson_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return ProgressOut(
        lesson_id=str(progress.lesson_id),
        status=progress.status.value,
        completed_at=progress.completed_at.isoformat() if progress.completed_at else None,
    )


@router.post("/lessons/{lesson_id}/slides/upload", response_model=SlideDeckStatusOut)
async def upload_slides(
    lesson_id: uuid.UUID,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_active_role(UserRole.TEACHER, UserRole.ADMIN)),
) -> SlideDeckStatusOut:
    deck = await slide_upload_service.upload_slide_deck(
        db, lesson_id=lesson_id, user=current_user, file=file
    )
    return SlideDeckStatusOut(
        slide_deck_id=deck.id,
        status=deck.status,
        processing_error=deck.processing_error,
        total_pages=0,
    )


@router.get("/lessons/{lesson_id}/slides/status", response_model=SlideDeckStatusOut)
async def slide_upload_status(
    lesson_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> SlideDeckStatusOut:
    await lesson_service.assert_can_view_lesson_id(db, lesson_id=lesson_id, user=current_user)
    deck = await slide_upload_service.get_latest_deck_status(db, lesson_id=lesson_id)
    if deck is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Bài học chưa có slide nào được tải lên."
        )
    total_pages = await db.scalar(
        select(func.count()).select_from(SlidePage).where(SlidePage.slide_deck_id == deck.id)
    )
    return SlideDeckStatusOut(
        slide_deck_id=deck.id,
        status=deck.status,
        processing_error=deck.processing_error,
        total_pages=total_pages or 0,
    )


@router.get("/lessons/{lesson_id}/slides/{page_number}")
async def get_slide_image(
    lesson_id: uuid.UUID,
    page_number: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> Response:
    lesson = await lesson_service.get_lesson_or_404(db, lesson_id)
    course = await db.get(Course, lesson.course_id)
    if course is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy khóa học."
        )
    await lesson_service.assert_can_view_lesson(db, course=course, user=current_user)

    deck = await db.scalar(
        select(SlideDeck)
        .where(SlideDeck.lesson_id == lesson_id, SlideDeck.status == SlideDeckStatus.READY)
        .order_by(SlideDeck.created_at.desc())
        .limit(1)
    )
    if deck is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy slide.")

    page = await db.scalar(
        select(SlidePage).where(
            SlidePage.slide_deck_id == deck.id, SlidePage.page_number == page_number
        )
    )
    if page is None or page.image_path is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Không có ảnh cho trang này."
        )

    image_bytes = storage_service.read_bytes(page.image_path)
    return Response(content=image_bytes, media_type="image/png")


# --- Round 17: personal slide annotations (Student only; see services/annotation_service.py) -------------------
@router.get("/lessons/{lesson_id}/annotations")
async def list_my_annotations(
    lesson_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_active_role(UserRole.STUDENT)),
) -> dict:
    return await annotation_service.list_mine(db, lesson_id=lesson_id, user=current_user)


@router.post("/lessons/{lesson_id}/annotations")
async def create_annotation(
    lesson_id: uuid.UUID,
    payload: AnnotationCreate,
    response: Response,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_active_role(UserRole.STUDENT)),
) -> dict:
    data = payload.model_dump()
    data["points"] = [p.model_dump() for p in payload.points]
    item, created = await annotation_service.create(db, lesson_id=lesson_id, user=current_user, payload=data)
    response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
    return item


@router.patch("/annotations/{annotation_id}")
async def update_annotation(
    annotation_id: uuid.UUID,
    payload: AnnotationUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_active_role(UserRole.STUDENT)),
) -> dict:
    data = payload.model_dump(exclude_unset=True)
    if payload.points is not None:
        data["points"] = [p.model_dump() for p in payload.points]
    return await annotation_service.update_mine(db, annotation_id=annotation_id, user=current_user, payload=data)


@router.delete("/annotations/{annotation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_annotation(
    annotation_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_active_role(UserRole.STUDENT)),
) -> Response:
    await annotation_service.delete_mine(db, annotation_id=annotation_id, user=current_user)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/lessons/{lesson_id}/annotations/clear")
async def clear_page_annotations(
    lesson_id: uuid.UUID,
    payload: AnnotationClear,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_active_role(UserRole.STUDENT)),
) -> dict:
    removed = await annotation_service.clear_page(db, lesson_id=lesson_id, user=current_user, page_number=payload.page_number)
    return {"removed": removed}
