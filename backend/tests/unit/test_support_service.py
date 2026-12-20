import uuid
from unittest.mock import AsyncMock, MagicMock

from app.models.enums import UserRole
from app.models.user import User
from app.schemas.support import SupportRequestCreate
from app.services import support_service


def _make_user() -> User:
    return User(
        id=uuid.uuid4(),
        email="student@example.com",
        hashed_password="x",
        full_name="Student One",
        role=UserRole.STUDENT,
        is_active=True,
    )


async def test_create_support_request_persists_with_current_user_id() -> None:
    user = _make_user()
    db = MagicMock()
    db.add = MagicMock()
    db.commit = AsyncMock()
    db.refresh = AsyncMock()

    lesson_id = uuid.uuid4()
    result = await support_service.create_support_request(
        db,
        user=user,
        payload=SupportRequestCreate(lessonId=lesson_id, message="Slide 3 bị lỗi hình ảnh"),
    )

    assert result.user_id == user.id
    assert result.lesson_id == lesson_id
    assert result.message == "Slide 3 bị lỗi hình ảnh"
    # status isn't assigned by create_support_request itself -- it relies on
    # the model's own column default, which only applies on a real flush/
    # commit (not simulated by this mocked session), so it's not asserted here.
    db.add.assert_called_once()
    db.commit.assert_awaited_once()
