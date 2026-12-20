"""Speaking Practice content catalog — imported from the SpeakUp CSV export
(see `app/services/speaking_content_import_service.py` and
`app/db/import_speaking_content.py`). Deliberately separate real tables
with real columns, NOT JSONB blobs on SlidePage: unlike SlidePage's
AI-extracted, free-form `key_vocabulary`/`dialogue_example` fields, this
content is already structured at the source (one row per word/sentence/
question, with consistent columns) and needs to be filtered/queried by
sub-field (CEFR level, topic, category) -- exactly the case the project's
own existing convention (see lesson.py's SlidePage docstring) reserves for
real columns rather than JSONB.

Deliberately NOT nested under Lesson/Course: Speaking Practice's
Category/Topic hierarchy doesn't match Course/Lesson semantics (no teacher
ownership, no enrollment gate, no slide decks) -- forcing it into the
existing hierarchy would be the "changing backend architecture only for
convenience" this feature was told to avoid. These tables are intentionally
standalone; `SpeakingSubmission` links to them via nullable FKs only
(see models/speaking.py), never the other way around.
"""

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, UUIDPKMixin

if TYPE_CHECKING:
    from app.models.speaking import SpeakingSubmission


class SpeakingCategory(UUIDPKMixin, TimestampMixin, Base):
    """Top-level grouping -- exactly the 2 categories the SpeakUp export has
    today (Daily Conversation, IELTS-style), but not hardcoded as a Python
    enum: the importer discovers categories from the data directory's own
    folder names, so a future 3rd category needs no code change here."""

    __tablename__ = "speaking_categories"

    code: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    order_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    topics: Mapped[list["SpeakingTopic"]] = relationship(
        back_populates="category",
        cascade="all, delete-orphan",
        order_by="SpeakingTopic.order_index",
    )


class SpeakingTopic(UUIDPKMixin, TimestampMixin, Base):
    """`external_code` preserves the SpeakUp source's own topic code
    (`D01`, `T01`, ...) verbatim -- this is the stable identifier across
    importer reruns, never re-derived from the display title."""

    __tablename__ = "speaking_topics"
    __table_args__ = (UniqueConstraint("external_code", name="uq_speaking_topics_external_code"),)

    category_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("speaking_categories.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    external_code: Mapped[str] = mapped_column(String(32), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    source_slug: Mapped[str] = mapped_column(String(255), nullable=False)
    order_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Relative path of the source folder within the configured data
    # directory, e.g. "daily_conversation/D01_greetings_introductions" --
    # kept for traceability back to the original CSV export, not for any
    # runtime file access after import.
    source_path: Mapped[str] = mapped_column(String(512), nullable=False)

    category: Mapped["SpeakingCategory"] = relationship(back_populates="topics")
    vocabulary_items: Mapped[list["SpeakingVocabularyItem"]] = relationship(
        back_populates="topic", cascade="all, delete-orphan"
    )
    reference_sentences: Mapped[list["SpeakingReferenceSentence"]] = relationship(
        back_populates="topic", cascade="all, delete-orphan"
    )
    questions: Mapped[list["SpeakingQuestion"]] = relationship(
        back_populates="topic", cascade="all, delete-orphan"
    )


class SpeakingVocabularyItem(UUIDPKMixin, TimestampMixin, Base):
    __tablename__ = "speaking_vocabulary_items"
    __table_args__ = (
        UniqueConstraint("external_id", name="uq_speaking_vocabulary_items_external_id"),
    )

    topic_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("speaking_topics.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # Deterministic "{topic_code}:vocabulary:{sha256(normalized full row)[:16]}"
    # -- see speaking_content_import_service.py's `build_external_id()`.
    # Hashes the WHOLE normalized row (every column), not just the English
    # word, so two genuinely different rows that happen to share one field
    # (e.g. the same example sentence reused for two words) are never
    # collapsed into the same external_id.
    external_id: Mapped[str] = mapped_column(String(96), nullable=False)

    english_word: Mapped[str] = mapped_column(Text, nullable=False)
    vietnamese_meaning: Mapped[str | None] = mapped_column(Text, nullable=True)
    ipa: Mapped[str | None] = mapped_column(Text, nullable=True)
    example_sentence: Mapped[str | None] = mapped_column(Text, nullable=True)
    example_translation: Mapped[str | None] = mapped_column(Text, nullable=True)
    image_link: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Present as a column because the source CSV has this field -- empirically
    # confirmed empty in every row of the current export (0/1208), but never
    # assumed to stay that way; NULL here means "not provided by source", not
    # "known to be absent".
    difficulty_tier: Mapped[str | None] = mapped_column(String(64), nullable=True)
    cefr_level: Mapped[str | None] = mapped_column(String(16), nullable=True)

    source_file: Mapped[str] = mapped_column(String(512), nullable=False)
    source_row_number: Mapped[int] = mapped_column(Integer, nullable=False)

    topic: Mapped["SpeakingTopic"] = relationship(back_populates="vocabulary_items")


class SpeakingReferenceSentence(UUIDPKMixin, TimestampMixin, Base):
    __tablename__ = "speaking_reference_sentences"
    __table_args__ = (
        UniqueConstraint("external_id", name="uq_speaking_reference_sentences_external_id"),
    )

    topic_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("speaking_topics.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    external_id: Mapped[str] = mapped_column(String(96), nullable=False)

    sentence_text: Mapped[str] = mapped_column(Text, nullable=False)
    ipa: Mapped[str | None] = mapped_column(Text, nullable=True)
    vietnamese_translation: Mapped[str | None] = mapped_column(Text, nullable=True)
    # e.g. "tatoeba:10773636" -- verbatim from the source CSV's "Source Page".
    source_page: Mapped[str | None] = mapped_column(String(255), nullable=True)
    difficulty_tier: Mapped[str | None] = mapped_column(String(64), nullable=True)
    cefr_level: Mapped[str | None] = mapped_column(String(16), nullable=True)
    image_link: Mapped[str | None] = mapped_column(Text, nullable=True)

    source_file: Mapped[str] = mapped_column(String(512), nullable=False)
    source_row_number: Mapped[int] = mapped_column(Integer, nullable=False)

    topic: Mapped["SpeakingTopic"] = relationship(back_populates="reference_sentences")
    submissions: Mapped[list["SpeakingSubmission"]] = relationship(
        back_populates="reference_sentence"
    )


class SpeakingQuestion(UUIDPKMixin, TimestampMixin, Base):
    __tablename__ = "speaking_questions"
    __table_args__ = (
        UniqueConstraint("external_id", name="uq_speaking_questions_external_id"),
    )

    topic_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("speaking_topics.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    external_id: Mapped[str] = mapped_column(String(96), nullable=False)

    question_text: Mapped[str] = mapped_column(Text, nullable=False)
    source_type: Mapped[str | None] = mapped_column(String(128), nullable=True)
    source_page: Mapped[str | None] = mapped_column(String(255), nullable=True)
    difficulty_tier: Mapped[str | None] = mapped_column(String(64), nullable=True)
    cefr_level: Mapped[str | None] = mapped_column(String(16), nullable=True)

    source_file: Mapped[str] = mapped_column(String(512), nullable=False)
    source_row_number: Mapped[int] = mapped_column(Integer, nullable=False)

    topic: Mapped["SpeakingTopic"] = relationship(back_populates="questions")
    submissions: Mapped[list["SpeakingSubmission"]] = relationship(
        back_populates="reference_question"
    )
