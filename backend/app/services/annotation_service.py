"""Round 17: persistent PERSONAL slide annotations (Requirements §5.3 annotation toolbar, §5.7 "Học viên tự ghi chú riêng khi học, lưu theo từng slide/trang").

Ownership model (same as student_notes): a Student who may view the lesson owns their annotations; every query is scoped WHERE user_id = <caller>, so another
user's annotation is indistinguishable from a missing one (404, nothing revealed). An annotation is bound to one slide PAGE row of the lesson's active deck:
if a Teacher uploads a new deck, the old annotations stay attached to the old pages and are no longer shown (they annotated a different slide).
Removal is a soft delete (`deleted_at`): the runtime database role has no DELETE (decision D3).
Coordinates are the viewer's normalised page coordinates (0..1 of the slide box), exactly what the canvas already used.
"""
import uuid
from datetime import UTC, datetime

from fastapi import HTTPException, status
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.course import Course
from app.models.enums import UserRole
from app.models.lesson import SlideAnnotation, SlidePage
from app.models.user import User
from app.services.lesson_service import (
    _active_slide_deck,
    _get_slide_page_or_404,
    assert_can_view_lesson,
    get_lesson_or_404,
)

KINDS = {"pen", "highlighter", "text"}
MAX_POINTS = 2000
MAX_TEXT = 500
MAX_LIVE_PER_PAGE = 300
COORD_DECIMALS = 4


def _not_found() -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy chú thích.")


def _validate_points(kind: str, points: list) -> list[dict]:
    if not isinstance(points, list) or not points:
        raise HTTPException(status_code=422, detail="Chú thích phải có ít nhất một điểm.")
    if len(points) > MAX_POINTS:
        raise HTTPException(status_code=422, detail=f"Nét vẽ quá dài (tối đa {MAX_POINTS} điểm).")
    if kind == "text" and len(points) != 1:
        raise HTTPException(status_code=422, detail="Chú thích chữ có đúng một vị trí.")
    if kind != "text" and len(points) < 2:
        raise HTTPException(status_code=422, detail="Nét vẽ cần ít nhất hai điểm.")
    out = []
    for p in points:
        try:
            x, y = float(p["x"]), float(p["y"])
        except (KeyError, TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail="Tọa độ chú thích không hợp lệ.") from exc
        if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0) or x != x or y != y:  # x != x rejects NaN
            raise HTTPException(status_code=422, detail="Tọa độ chú thích phải nằm trong trang slide (0–1).")
        out.append({"x": round(x, COORD_DECIMALS), "y": round(y, COORD_DECIMALS)})
    return out


def _validate_text(kind: str, text: str | None) -> str | None:
    if kind != "text":
        if text is not None:
            raise HTTPException(status_code=422, detail="Chỉ chú thích chữ mới có nội dung chữ.")
        return None
    text = (text or "").strip()
    if not text:
        raise HTTPException(status_code=422, detail="Nội dung chú thích chữ không được để trống.")
    if len(text) > MAX_TEXT:
        raise HTTPException(status_code=422, detail=f"Chú thích chữ tối đa {MAX_TEXT} ký tự.")
    return text


async def _authorize(db: AsyncSession, *, lesson_id: uuid.UUID, user: User) -> None:
    lesson = await get_lesson_or_404(db, lesson_id)
    course = await db.get(Course, lesson.course_id)
    if course is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy khóa học.")
    if user.role != UserRole.STUDENT:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Chỉ học viên mới lưu được chú thích cá nhân.")
    await assert_can_view_lesson(db, course=course, user=user)


def out(a: SlideAnnotation, page_number: int) -> dict:
    return {
        "id": str(a.id), "pageNumber": page_number, "kind": a.kind, "color": a.color, "size": a.size, "points": a.points, "text": a.text,
        "createdAt": a.created_at.isoformat() if a.created_at else None, "updatedAt": a.updated_at.isoformat() if a.updated_at else None,
    }


async def list_mine(db: AsyncSession, *, lesson_id: uuid.UUID, user: User) -> dict:
    await _authorize(db, lesson_id=lesson_id, user=user)
    deck = await _active_slide_deck(db, lesson_id)
    if deck is None:
        return {"lessonId": str(lesson_id), "items": []}
    page_numbers = {p.id: p.page_number for p in deck.pages}
    rows = (await db.execute(
        select(SlideAnnotation).where(
            SlideAnnotation.user_id == user.id,
            SlideAnnotation.slide_page_id.in_(list(page_numbers)),
            SlideAnnotation.deleted_at.is_(None),
        ).order_by(SlideAnnotation.created_at, SlideAnnotation.id)
    )).scalars().all()
    return {"lessonId": str(lesson_id), "items": [out(a, page_numbers[a.slide_page_id]) for a in rows]}


async def create(db: AsyncSession, *, lesson_id: uuid.UUID, user: User, payload: dict) -> tuple[dict, bool]:
    """Returns (annotation, created). The client supplies the id (idempotent retry): the same id from the same owner on the same page returns the stored
    annotation; an id that exists for anything else is a conflict (and reveals nothing)."""
    await _authorize(db, lesson_id=lesson_id, user=user)
    kind = payload.get("kind")
    if kind not in KINDS:
        raise HTTPException(status_code=422, detail="Loại chú thích không hợp lệ.")
    page = await _get_slide_page_or_404(db, lesson_id=lesson_id, page_number=int(payload["page_number"]))
    points = _validate_points(kind, payload.get("points"))
    text = _validate_text(kind, payload.get("text"))
    ann_id: uuid.UUID = payload["id"]

    existing = await db.get(SlideAnnotation, ann_id)
    if existing is not None:
        if existing.user_id == user.id and existing.slide_page_id == page.id and existing.deleted_at is None:
            return out(existing, page.page_number), False
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Mã chú thích này đã được sử dụng.")

    live = await db.scalar(select(func.count()).select_from(SlideAnnotation).where(
        SlideAnnotation.user_id == user.id, SlideAnnotation.slide_page_id == page.id, SlideAnnotation.deleted_at.is_(None)))
    if (live or 0) >= MAX_LIVE_PER_PAGE:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"Mỗi trang có tối đa {MAX_LIVE_PER_PAGE} chú thích. Hãy xóa bớt trước khi vẽ thêm.")

    ann = SlideAnnotation(id=ann_id, user_id=user.id, slide_page_id=page.id, kind=kind, color=payload["color"], size=int(payload["size"]), points=points, text=text)
    db.add(ann)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        again = await db.get(SlideAnnotation, ann_id)
        if again is not None and again.user_id == user.id and again.slide_page_id == page.id and again.deleted_at is None:
            return out(again, page.page_number), False  # a concurrent retry of the same request won the race
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Mã chú thích này đã được sử dụng.")
    await db.refresh(ann)
    return out(ann, page.page_number), True


async def _mine_or_404(db: AsyncSession, *, annotation_id: uuid.UUID, user: User) -> tuple[SlideAnnotation, SlidePage]:
    ann = await db.get(SlideAnnotation, annotation_id)
    if ann is None or ann.user_id != user.id or ann.deleted_at is not None:
        raise _not_found()
    page = await db.get(SlidePage, ann.slide_page_id)
    if page is None:
        raise _not_found()
    from app.models.lesson import SlideDeck

    deck = await db.get(SlideDeck, page.slide_deck_id)
    if deck is None:
        raise _not_found()
    # the caller must still be allowed to view the lesson (e.g. not unenrolled / course not hidden)
    await _authorize(db, lesson_id=deck.lesson_id, user=user)
    return ann, page


async def update_mine(db: AsyncSession, *, annotation_id: uuid.UUID, user: User, payload: dict) -> dict:
    ann, page = await _mine_or_404(db, annotation_id=annotation_id, user=user)
    if "color" in payload and payload["color"] is not None:
        ann.color = payload["color"]
    if "size" in payload and payload["size"] is not None:
        ann.size = int(payload["size"])
    if "points" in payload and payload["points"] is not None:
        ann.points = _validate_points(ann.kind, payload["points"])
    if "text" in payload and payload["text"] is not None:
        ann.text = _validate_text(ann.kind, payload["text"])
    ann.updated_at = datetime.now(UTC)
    await db.commit()
    await db.refresh(ann)
    return out(ann, page.page_number)


async def delete_mine(db: AsyncSession, *, annotation_id: uuid.UUID, user: User) -> None:
    ann, _ = await _mine_or_404(db, annotation_id=annotation_id, user=user)
    ann.deleted_at = datetime.now(UTC)
    await db.commit()


async def clear_page(db: AsyncSession, *, lesson_id: uuid.UUID, user: User, page_number: int) -> int:
    await _authorize(db, lesson_id=lesson_id, user=user)
    page = await _get_slide_page_or_404(db, lesson_id=lesson_id, page_number=page_number)
    result = await db.execute(
        update(SlideAnnotation)
        .where(SlideAnnotation.user_id == user.id, SlideAnnotation.slide_page_id == page.id, SlideAnnotation.deleted_at.is_(None))
        .values(deleted_at=func.now(), updated_at=func.now())
    )
    await db.commit()
    return int(result.rowcount or 0)
