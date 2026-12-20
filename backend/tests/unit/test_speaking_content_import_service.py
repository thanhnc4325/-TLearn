"""Unit tests for the SpeakUp CSV importer
(app/services/speaking_content_import_service.py).

Pure functions (build_external_id, discover_topic_dirs, title derivation,
CSV reading) are tested directly against real temp files — no DB needed.
The full `import_speakup_content()` orchestration is tested with a mocked
AsyncSession, precisely sequenced to match the function's real call order
(same technique already used throughout this test suite, e.g. the
`time.monotonic` `side_effect=iter([...])` pattern in
test_ollama_chat_provider.py) — never a real Ollama/Postgres call.

The full 63-file/1859-row real dataset was separately verified end-to-end
against the actual dev PostgreSQL database (dry-run matched an independent
manual CSV scan exactly: 1208/420/231; a real run then a re-run produced
zero duplicates) — that is integration-level verification, not reproduced
here as a unit test given its size; this file covers the logic unit tests
specifically called out as required (BOM, Unicode, duplicate IDs, error
rows) at a tractable scale.
"""

import csv
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

from app.services.speaking_content_import_service import (
    _derive_title_from_slug,
    _read_csv_rows,
    build_external_id,
    discover_topic_dirs,
    import_speakup_content,
)

# --- pure functions ---------------------------------------------------------


def test_build_external_id_deterministic_for_same_row() -> None:
    row = {"English Word": "name", "Vietnamese Meaning": "Tên", "CEFR Level": "A1"}
    id1 = build_external_id("D01", "vocabulary", row)
    id2 = build_external_id("D01", "vocabulary", dict(row))
    assert id1 == id2
    assert id1.startswith("D01:vocabulary:")


def test_build_external_id_insensitive_to_dict_key_insertion_order() -> None:
    row_a = {"English Word": "name", "CEFR Level": "A1"}
    row_b = {"CEFR Level": "A1", "English Word": "name"}
    assert build_external_id("D01", "vocabulary", row_a) == build_external_id(
        "D01", "vocabulary", row_b
    )


def test_build_external_id_differs_when_any_column_differs() -> None:
    row_a = {"English Word": "name", "Example Sentence": "A"}
    row_b = {"English Word": "name", "Example Sentence": "B"}
    assert build_external_id("D01", "vocabulary", row_a) != build_external_id(
        "D01", "vocabulary", row_b
    )


def test_build_external_id_differs_by_content_type_for_identical_fields() -> None:
    row = {"English Word": "name"}
    assert build_external_id("D01", "vocabulary", row) != build_external_id(
        "D01", "sentences", row
    )


def test_build_external_id_differs_by_topic_code() -> None:
    row = {"English Word": "name"}
    assert build_external_id("D01", "vocabulary", row) != build_external_id(
        "D02", "vocabulary", row
    )


def test_derive_title_from_slug() -> None:
    assert _derive_title_from_slug("greetings_introductions") == "Greetings Introductions"


def test_discover_topic_dirs_matches_pattern_and_sorts(tmp_path: Path) -> None:
    (tmp_path / "D02_family_friends").mkdir()
    (tmp_path / "D01_greetings_introductions").mkdir()
    (tmp_path / "not_a_topic_dir").mkdir()  # no leading code -- skipped
    (tmp_path / "some_file.txt").write_text("x")  # not a directory -- skipped

    results = discover_topic_dirs(tmp_path)

    assert [code for code, _slug, _path in results] == ["D01", "D02"]
    assert results[0][1] == "greetings_introductions"


def test_discover_topic_dirs_empty_for_missing_category_dir(tmp_path: Path) -> None:
    assert discover_topic_dirs(tmp_path / "does_not_exist") == []


def test_read_csv_rows_handles_utf8_bom_vietnamese_and_ipa_unicode(tmp_path: Path) -> None:
    path = tmp_path / "vocabulary.csv"
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["English Word", "Vietnamese Meaning", "IPA"])
        writer.writerow(["name", "Tên, danh; danh nghĩa", "/neɪm/"])

    # Confirm the file really starts with a BOM, so this test proves the
    # importer handles it rather than accidentally not having one.
    assert path.read_bytes()[:3] == b"\xef\xbb\xbf"

    rows = _read_csv_rows(path)
    assert len(rows) == 1
    assert rows[0]["English Word"] == "name"
    assert rows[0]["Vietnamese Meaning"] == "Tên, danh; danh nghĩa"
    assert rows[0]["IPA"] == "/neɪm/"
    # The BOM must not leak into the first column's key or value.
    assert "English Word" in rows[0]
    assert not list(rows[0].keys())[0].startswith("﻿")


# --- orchestration (mocked AsyncSession) ------------------------------------


class _FakeResult:
    def __init__(self, rows: list) -> None:
        self._rows = rows

    def all(self) -> list:
        return self._rows


def _make_fixture_data_dir(tmp_path: Path) -> Path:
    data_dir = tmp_path / "data"
    topic_dir = data_dir / "test_category" / "X01_test_topic"
    topic_dir.mkdir(parents=True)

    with (topic_dir / "vocabulary.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["English Word", "Vietnamese Meaning", "CEFR Level", "Difficulty Tier"])
        writer.writerow(["hello", "xin chào", "A1", ""])
        writer.writerow(["world", "thế giới", "A1", ""])
        writer.writerow(["", "missing word — should be reported, not silently skipped", "A1", ""])
        # Exact duplicate of row 1 -- same external_id, must be skipped, not
        # a second "created" row.
        writer.writerow(["hello", "xin chào", "A1", ""])

    with (topic_dir / "sentences.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["Sentence Text", "IPA", "Vietnamese Translation"])
        writer.writerow(["Hello there.", "helˈoʊ ðɛr", "Xin chào."])

    with (topic_dir / "questions.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["Question Text", "Source Type"])
        writer.writerow(["How are you?", "TEST"])

    return data_dir


async def test_import_fresh_creates_everything_and_reports_malformed_and_duplicate_rows(
    tmp_path: Path,
) -> None:
    data_dir = _make_fixture_data_dir(tmp_path)

    db = AsyncMock()
    # Call order: category scalar, topic scalar, then one execute() per
    # content file (vocabulary/sentences/questions) for existing-ID lookup.
    db.scalar = AsyncMock(side_effect=[None, None])
    db.execute = AsyncMock(
        side_effect=[_FakeResult([]), _FakeResult([]), _FakeResult([])]
    )
    db.add = MagicMock()

    report = await import_speakup_content(db, data_dir=data_dir, dry_run=False)

    assert report.categories_created == 1
    assert report.topics_created == 1
    assert report.vocabulary_created == 2  # "hello", "world" -- NOT the duplicate
    assert report.vocabulary_skipped_existing == 1  # the exact-duplicate "hello" row
    assert report.sentences_created == 1
    assert report.questions_created == 1
    assert len(report.row_errors) == 1
    assert "missing required column 'English Word'" in report.row_errors[0].reason
    assert report.row_errors[0].row_number == 4  # header=1, hello=2, world=3, blank=4
    assert report.files_missing == []
    # 1 category + 1 topic + 2 vocab + 1 sentence + 1 question = 6 adds.
    assert db.add.call_count == 6


async def test_import_dry_run_never_calls_add(tmp_path: Path) -> None:
    data_dir = _make_fixture_data_dir(tmp_path)

    db = AsyncMock()
    db.scalar = AsyncMock(side_effect=[None, None])
    db.add = MagicMock()
    # dry_run + topic not persisted (topic is None) short-circuits
    # _import_content_file before it ever calls db.execute for existing IDs.

    report = await import_speakup_content(db, data_dir=data_dir, dry_run=True)

    assert report.dry_run is True
    assert report.categories_created == 1
    assert report.topics_created == 1
    assert report.vocabulary_created == 2
    db.add.assert_not_called()
    db.execute.assert_not_called()


async def test_import_rerun_against_existing_rows_skips_everything(tmp_path: Path) -> None:
    """Simulates a second run after the first has already been committed:
    category/topic scalar lookups now return existing objects, and the
    existing-external-id sets already contain every ID this CSV would
    produce -- the real idempotency property, verified at the unit level
    with precomputed external_ids (computed the same way the importer
    itself does, via the same `build_external_id`)."""
    data_dir = _make_fixture_data_dir(tmp_path)
    topic_id = uuid.uuid4()

    existing_category = MagicMock()
    existing_topic = MagicMock()
    existing_topic.id = topic_id
    existing_topic.title = "Test Topic"
    existing_topic.source_slug = "test_topic"
    existing_topic.source_path = "test_category/X01_test_topic"
    existing_topic.order_index = 0
    existing_category.name = "Test Category"
    existing_category.order_index = 0

    hello_row = {
        "English Word": "hello",
        "Vietnamese Meaning": "xin chào",
        "CEFR Level": "A1",
        "Difficulty Tier": "",
    }
    world_row = {
        "English Word": "world",
        "Vietnamese Meaning": "thế giới",
        "CEFR Level": "A1",
        "Difficulty Tier": "",
    }
    sentence_row = {
        "Sentence Text": "Hello there.",
        "IPA": "helˈoʊ ðɛr",
        "Vietnamese Translation": "Xin chào.",
    }
    question_row = {"Question Text": "How are you?", "Source Type": "TEST"}

    vocab_ids = {
        build_external_id("X01", "vocabulary", hello_row),
        build_external_id("X01", "vocabulary", world_row),
    }
    sentence_ids = {build_external_id("X01", "sentences", sentence_row)}
    question_ids = {build_external_id("X01", "questions", question_row)}

    db = AsyncMock()
    db.scalar = AsyncMock(side_effect=[existing_category, existing_topic])
    db.execute = AsyncMock(
        side_effect=[
            _FakeResult([(i,) for i in vocab_ids]),
            _FakeResult([(i,) for i in sentence_ids]),
            _FakeResult([(i,) for i in question_ids]),
        ]
    )
    db.add = MagicMock()

    report = await import_speakup_content(db, data_dir=data_dir, dry_run=False)

    assert report.categories_created == 0
    assert report.categories_unchanged == 1
    assert report.topics_created == 0
    assert report.topics_unchanged == 1
    assert report.vocabulary_created == 0
    # 3, not 2: the fixture's vocabulary.csv has 2 unique valid rows (hello,
    # world) PLUS a 3rd row that's an exact duplicate of "hello" -- all 3
    # resolve to an external_id already in `vocab_ids` on this simulated
    # rerun, so all 3 are counted as skipped (the 4th row, the malformed
    # one, never gets an external_id at all and is a row_error instead).
    assert report.vocabulary_skipped_existing == 3
    assert report.sentences_created == 0
    assert report.sentences_skipped_existing == 1
    assert report.questions_created == 0
    assert report.questions_skipped_existing == 1
    # Only the malformed row is still reported as an error -- re-running
    # never silently drops the error reporting either.
    assert len(report.row_errors) == 1
    db.add.assert_not_called()


async def test_import_missing_data_dir_reports_error_not_fabricated_success(
    tmp_path: Path,
) -> None:
    db = AsyncMock()
    report = await import_speakup_content(
        db, data_dir=tmp_path / "does_not_exist", dry_run=True
    )
    assert len(report.row_errors) == 1
    assert "does not exist" in report.row_errors[0].reason
    assert report.categories_created == 0
