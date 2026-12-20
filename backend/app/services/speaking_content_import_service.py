"""Importer for the Speaking Practice content catalog (SpeakUp CSV export).

Usage: see app/db/import_speaking_content.py (CLI entry point). This module
is the pure logic -- it never opens its own DB session, so it is directly
unit-testable with a mocked/real AsyncSession.

ID scheme (LOCAL-SPEAKUP-INTEGRATION):
- Category.code / Topic.external_code are STABLE, human-meaningful keys
  (the folder slug, and the source's own "D01"/"T01" code) -- re-running the
  importer updates these rows in place if their derived fields changed.
- Vocabulary/Sentence/Question rows have NO stable key in the source CSVs
  at all (confirmed: no id column in any of the 63 inspected files) -- their
  `external_id` is a deterministic hash of the ENTIRE normalized row (every
  column, not just one field), prefixed with the topic code and content
  type. This means: an unchanged row re-imports as a no-op (same hash,
  already exists, skipped); a row whose content changes produces a NEW
  external_id and is inserted as an ADDITIONAL row rather than overwriting
  the old one in place -- this is a deliberate, documented consequence of
  using a content-derived ID (there is no "update" case for these three
  tables, only "created" vs "skipped_existing"). Old rows are NEVER deleted
  by this importer, per the explicit no-destructive-sync constraint; a
  content fix in the source CSV will leave the stale row orphaned until a
  separately-approved cleanup mechanism exists.
"""

import csv
import hashlib
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.speaking_content import (
    SpeakingCategory,
    SpeakingQuestion,
    SpeakingReferenceSentence,
    SpeakingTopic,
    SpeakingVocabularyItem,
)

# Falls back to title-casing an unknown folder slug rather than failing --
# the only 2 categories in the current export are listed here for a nicer
# display name; a future 3rd category folder is still imported correctly,
# just with an auto-derived (not hand-curated) display name.
KNOWN_CATEGORY_DISPLAY_NAMES: dict[str, str] = {
    "daily_conversation": "Daily Conversation",
    "ielts_generated": "IELTS-style",
}

TOPIC_DIR_PATTERN = re.compile(r"^([A-Za-z]+\d+)_(.+)$")

CONTENT_FILES = ("vocabulary.csv", "sentences.csv", "questions.csv")


@dataclass
class RowError:
    file: str
    row_number: int  # 1-indexed, counting the header row as row 1
    reason: str

    def __str__(self) -> str:
        return f"{self.file}:{self.row_number}: {self.reason}"


@dataclass
class ImportReport:
    dry_run: bool
    categories_created: int = 0
    categories_updated: int = 0
    categories_unchanged: int = 0
    topics_created: int = 0
    topics_updated: int = 0
    topics_unchanged: int = 0
    vocabulary_created: int = 0
    vocabulary_skipped_existing: int = 0
    sentences_created: int = 0
    sentences_skipped_existing: int = 0
    questions_created: int = 0
    questions_skipped_existing: int = 0
    files_processed: list[str] = field(default_factory=list)
    files_missing: list[str] = field(default_factory=list)
    row_errors: list[RowError] = field(default_factory=list)

    def summary_text(self) -> str:
        lines = [
            f"Import report ({'DRY RUN — nothing written' if self.dry_run else 'COMMITTED'})",
            f"  Categories: created={self.categories_created} updated={self.categories_updated} "
            f"unchanged={self.categories_unchanged}",
            f"  Topics:     created={self.topics_created} updated={self.topics_updated} "
            f"unchanged={self.topics_unchanged}",
            f"  Vocabulary: created={self.vocabulary_created} "
            f"skipped_existing={self.vocabulary_skipped_existing}",
            f"  Sentences:  created={self.sentences_created} "
            f"skipped_existing={self.sentences_skipped_existing}",
            f"  Questions:  created={self.questions_created} "
            f"skipped_existing={self.questions_skipped_existing}",
            f"  Files processed: {len(self.files_processed)}",
            f"  Files missing (not an error — a topic may legitimately lack one "
            f"content type): {len(self.files_missing)}",
            f"  Row errors: {len(self.row_errors)}",
        ]
        for err in self.row_errors:
            lines.append(f"    - {err}")
        return "\n".join(lines)


def _normalize_field(value: str | None) -> str:
    return (value or "").strip()


def build_external_id(topic_code: str, content_type: str, row: dict[str, str]) -> str:
    """Deterministic ID from the topic code + content type + a hash of the
    WHOLE normalized row (every column, sorted by column name, non-empty
    values only) -- not just one field, so two genuinely different rows
    that happen to share a single field value are never collapsed into the
    same ID."""
    normalized_parts = [
        f"{key}={_normalize_field(row.get(key))}" for key in sorted(row.keys())
    ]
    digest = hashlib.sha256("|".join(normalized_parts).encode("utf-8")).hexdigest()[:32]
    return f"{topic_code}:{content_type}:{digest}"


def _derive_title_from_slug(slug: str) -> str:
    return slug.replace("_", " ").strip().title()


def discover_topic_dirs(category_dir: Path) -> list[tuple[str, str, Path]]:
    """Returns (external_code, slug, dir_path) for every subdirectory of
    `category_dir` matching the `{CODE}_{slug}` pattern (e.g.
    `D01_greetings_introductions`), sorted by external_code. Directories not
    matching the pattern are skipped silently here but reported by the
    caller as `files_missing`-equivalent informational entries, never
    treated as a fatal error."""
    results: list[tuple[str, str, Path]] = []
    if not category_dir.is_dir():
        return results
    for entry in sorted(category_dir.iterdir()):
        if not entry.is_dir():
            continue
        match = TOPIC_DIR_PATTERN.match(entry.name)
        if not match:
            continue
        code, slug = match.group(1), match.group(2)
        results.append((code, slug, entry))
    return results


def _read_csv_rows(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        return list(reader)


async def _get_or_create_category(
    db: AsyncSession, *, code: str, order_index: int, dry_run: bool, report: ImportReport
) -> SpeakingCategory | None:
    existing = await db.scalar(select(SpeakingCategory).where(SpeakingCategory.code == code))
    display_name = KNOWN_CATEGORY_DISPLAY_NAMES.get(code, _derive_title_from_slug(code))
    if existing is not None:
        changed = existing.name != display_name or existing.order_index != order_index
        if changed:
            report.categories_updated += 1
            if not dry_run:
                existing.name = display_name
                existing.order_index = order_index
        else:
            report.categories_unchanged += 1
        return existing

    report.categories_created += 1
    if dry_run:
        return None
    category = SpeakingCategory(
        id=uuid.uuid4(), code=code, name=display_name, order_index=order_index
    )
    db.add(category)
    return category


async def _get_or_create_topic(
    db: AsyncSession,
    *,
    category: SpeakingCategory | None,
    category_id_for_new: uuid.UUID | None,
    external_code: str,
    title: str,
    source_slug: str,
    order_index: int,
    source_path: str,
    dry_run: bool,
    report: ImportReport,
) -> SpeakingTopic | None:
    existing = await db.scalar(
        select(SpeakingTopic).where(SpeakingTopic.external_code == external_code)
    )
    if existing is not None:
        changed = (
            existing.title != title
            or existing.source_slug != source_slug
            or existing.source_path != source_path
            or existing.order_index != order_index
        )
        if changed:
            report.topics_updated += 1
            if not dry_run:
                existing.title = title
                existing.source_slug = source_slug
                existing.source_path = source_path
                existing.order_index = order_index
        else:
            report.topics_unchanged += 1
        return existing

    report.topics_created += 1
    if dry_run:
        return None
    topic = SpeakingTopic(
        id=uuid.uuid4(),
        category_id=category.id if category is not None else category_id_for_new,
        external_code=external_code,
        title=title,
        source_slug=source_slug,
        order_index=order_index,
        source_path=source_path,
    )
    db.add(topic)
    return topic


_ContentModel = (
    type[SpeakingVocabularyItem] | type[SpeakingReferenceSentence] | type[SpeakingQuestion]
)


async def _existing_external_ids(
    db: AsyncSession, model: _ContentModel, topic_id: uuid.UUID
) -> set[str]:
    rows = await db.execute(select(model.external_id).where(model.topic_id == topic_id))
    return {r[0] for r in rows.all()}


_REQUIRED_COLUMN_BY_CONTENT_TYPE = {
    "vocabulary": "English Word",
    "sentences": "Sentence Text",
    "questions": "Question Text",
}


async def _import_content_file(
    db: AsyncSession,
    *,
    content_type: str,
    topic: SpeakingTopic | None,
    topic_external_code: str,
    file_path: Path,
    relative_source_file: str,
    dry_run: bool,
    report: ImportReport,
) -> None:
    required_column = _REQUIRED_COLUMN_BY_CONTENT_TYPE[content_type]
    rows = _read_csv_rows(file_path)
    report.files_processed.append(relative_source_file)

    # A brand-new topic (dry-run, never persisted) has zero existing rows by
    # definition -- no DB round-trip needed for that case.
    existing_ids: set[str] = set()
    model: _ContentModel
    if content_type == "vocabulary":
        model = SpeakingVocabularyItem
    elif content_type == "sentences":
        model = SpeakingReferenceSentence
    else:
        model = SpeakingQuestion
    if topic is not None:
        existing_ids = await _existing_external_ids(db, model, topic.id)

    for row_number, row in enumerate(rows, start=2):  # header = row 1
        required_value = _normalize_field(row.get(required_column))
        if not required_value:
            report.row_errors.append(
                RowError(
                    file=relative_source_file,
                    row_number=row_number,
                    reason=f"missing required column '{required_column}'",
                )
            )
            continue

        external_id = build_external_id(topic_external_code, content_type, row)
        if external_id in existing_ids:
            _bump_skipped(report, content_type)
            continue
        existing_ids.add(external_id)  # a literal duplicate within this same CSV run
        _bump_created(report, content_type)

        if dry_run or topic is None:
            continue

        difficulty_tier = _normalize_field(row.get("Difficulty Tier")) or None
        cefr_level = _normalize_field(row.get("CEFR Level")) or None

        if content_type == "vocabulary":
            db.add(
                SpeakingVocabularyItem(
                    id=uuid.uuid4(),
                    topic_id=topic.id,
                    external_id=external_id,
                    english_word=required_value,
                    vietnamese_meaning=_normalize_field(row.get("Vietnamese Meaning")) or None,
                    ipa=_normalize_field(row.get("IPA")) or None,
                    example_sentence=_normalize_field(row.get("Example Sentence")) or None,
                    example_translation=_normalize_field(row.get("Example Translation")) or None,
                    image_link=_normalize_field(row.get("Image Link")) or None,
                    difficulty_tier=difficulty_tier,
                    cefr_level=cefr_level,
                    source_file=relative_source_file,
                    source_row_number=row_number,
                )
            )
        elif content_type == "sentences":
            db.add(
                SpeakingReferenceSentence(
                    id=uuid.uuid4(),
                    topic_id=topic.id,
                    external_id=external_id,
                    sentence_text=required_value,
                    ipa=_normalize_field(row.get("IPA")) or None,
                    vietnamese_translation=_normalize_field(row.get("Vietnamese Translation"))
                    or None,
                    source_page=_normalize_field(row.get("Source Page")) or None,
                    difficulty_tier=difficulty_tier,
                    cefr_level=cefr_level,
                    image_link=_normalize_field(row.get("Image Link")) or None,
                    source_file=relative_source_file,
                    source_row_number=row_number,
                )
            )
        else:  # questions
            db.add(
                SpeakingQuestion(
                    id=uuid.uuid4(),
                    topic_id=topic.id,
                    external_id=external_id,
                    question_text=required_value,
                    source_type=_normalize_field(row.get("Source Type")) or None,
                    source_page=_normalize_field(row.get("Source Page")) or None,
                    difficulty_tier=difficulty_tier,
                    cefr_level=cefr_level,
                    source_file=relative_source_file,
                    source_row_number=row_number,
                )
            )


def _bump_skipped(report: ImportReport, content_type: str) -> None:
    if content_type == "vocabulary":
        report.vocabulary_skipped_existing += 1
    elif content_type == "sentences":
        report.sentences_skipped_existing += 1
    else:
        report.questions_skipped_existing += 1


def _bump_created(report: ImportReport, content_type: str) -> None:
    if content_type == "vocabulary":
        report.vocabulary_created += 1
    elif content_type == "sentences":
        report.sentences_created += 1
    else:
        report.questions_created += 1


async def import_speakup_content(
    db: AsyncSession, *, data_dir: Path, dry_run: bool
) -> ImportReport:
    report = ImportReport(dry_run=dry_run)

    if not data_dir.is_dir():
        report.row_errors.append(
            RowError(file=str(data_dir), row_number=0, reason="data directory does not exist")
        )
        return report

    category_order = 0
    for category_dir in sorted(p for p in data_dir.iterdir() if p.is_dir()):
        category_code = category_dir.name
        category = await _get_or_create_category(
            db, code=category_code, order_index=category_order, dry_run=dry_run, report=report
        )
        category_order += 1

        topic_order = 0
        for external_code, slug, topic_dir in discover_topic_dirs(category_dir):
            title = _derive_title_from_slug(slug)
            relative_dir = f"{category_code}/{topic_dir.name}"
            topic = await _get_or_create_topic(
                db,
                category=category,
                category_id_for_new=category.id if category is not None else None,
                external_code=external_code,
                title=title,
                source_slug=slug,
                order_index=topic_order,
                source_path=relative_dir,
                dry_run=dry_run,
                report=report,
            )
            topic_order += 1

            for filename, content_type in (
                ("vocabulary.csv", "vocabulary"),
                ("sentences.csv", "sentences"),
                ("questions.csv", "questions"),
            ):
                file_path = topic_dir / filename
                relative_source_file = f"{relative_dir}/{filename}"
                if not file_path.is_file():
                    report.files_missing.append(relative_source_file)
                    continue
                await _import_content_file(
                    db,
                    content_type=content_type,
                    topic=topic,
                    topic_external_code=external_code,
                    file_path=file_path,
                    relative_source_file=relative_source_file,
                    dry_run=dry_run,
                    report=report,
                )

    return report
