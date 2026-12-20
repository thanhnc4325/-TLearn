"""lowercase enum labels

Revision ID: 7c158c889d78
Revises: d25f848c55d4
Create Date: 2026-09-20 06:18:24.298474+00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '7c158c889d78'
down_revision: Union[str, None] = 'd25f848c55d4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# (enum_type_name, [(OLD_LABEL, new_label), ...])
# Non-destructive by design: ALTER TYPE ... RENAME VALUE only changes the
# catalog label text. Every row currently referencing the old label keeps
# pointing at the exact same enum value and reads back with the new label —
# no table rewrite, no casting, no data touched. This corrects a modeling
# oversight where SQLAlchemy's Enum() persisted Python enum *names*
# (STUDENT, PROCESSING, FAILED, ...) instead of `.value` (student,
# processing, failed, ...), which the API/frontend/Requirements.md all use.
ENUM_RENAMES: list[tuple[str, list[tuple[str, str]]]] = [
    ("user_role", [("STUDENT", "student"), ("TEACHER", "teacher"), ("ADMIN", "admin")]),
    (
        "course_level",
        [("BEGINNER", "beginner"), ("INTERMEDIATE", "intermediate"), ("ADVANCED", "advanced")],
    ),
    ("slide_file_type", [("PDF", "pdf"), ("PPTX", "pptx"), ("MD", "md")]),
    ("slide_deck_status", [("PROCESSING", "processing"), ("READY", "ready"), ("FAILED", "failed")]),
    ("feedback_rating", [("LIKE", "like"), ("DISLIKE", "dislike")]),
    ("chat_role", [("USER", "user"), ("ASSISTANT", "assistant")]),
    ("assignment_type", [("WRITING", "writing"), ("SPEAKING", "speaking"), ("QUIZ", "quiz")]),
    ("submission_status", [("PENDING", "pending"), ("GRADED", "graded")]),
    (
        "progress_status",
        [
            ("NOT_STARTED", "not_started"),
            ("IN_PROGRESS", "in_progress"),
            ("COMPLETED", "completed"),
        ],
    ),
    ("support_request_status", [("OPEN", "open"), ("RESOLVED", "resolved")]),
]


def upgrade() -> None:
    for enum_name, renames in ENUM_RENAMES:
        for old_label, new_label in renames:
            op.execute(f"ALTER TYPE {enum_name} RENAME VALUE '{old_label}' TO '{new_label}'")


def downgrade() -> None:
    for enum_name, renames in ENUM_RENAMES:
        for old_label, new_label in renames:
            op.execute(f"ALTER TYPE {enum_name} RENAME VALUE '{new_label}' TO '{old_label}'")
