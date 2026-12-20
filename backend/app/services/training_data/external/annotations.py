"""Annotation parsing + record validation for External Dataset Import (CSV, JSON, JSONL, TXT).

A format is only "supported" because it is parsed here and covered by tests. TXT means either a
tab-separated manifest (`audio_path<TAB>transcript` per line) or a sidecar `<audio stem>.txt`
holding that audio's transcript. Nothing here guesses: unknown/missing required fields become
per-record errors that the Admin sees in the preview.
"""

import csv
import io
import json
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

from app.models.enums import TrainingTaskType
from app.services.evaluation import rubric

MAX_ANNOTATION_BYTES = 20 * 1024 * 1024
MAX_ROWS = 100_000
MAX_TRANSCRIPT_CHARS = 5000

SCHEMA_FOR_TASK = {
    TrainingTaskType.ASR: "transcript",
    TrainingTaskType.SPEAKING_SCORING: "scores",
    TrainingTaskType.PRONUNCIATION: "pronunciation_labels",
    TrainingTaskType.DIALOGUE_EVALUATION: "dialogue",
}

_ALIASES = {
    "audio": ("audio", "audio_path", "audio_file", "file", "filename", "path", "wav", "wav_path"),
    "transcript": ("transcript", "text", "transcription", "sentence", "label"),
    "language": ("language", "lang", "locale"),
    "speaker_id": ("speaker_id", "speaker", "client_id", "spk"),
    "reference_text": ("reference_text", "reference", "prompt", "target_text"),
    "phoneme_labels": ("phoneme_labels", "phonemes", "pronunciation_labels"),
    "dialogue": ("dialogue", "conversation"),
    "evaluation": ("evaluation", "evaluation_label", "dialogue_evaluation"),
    "content": ("content", "score_content"),
    "grammar": ("grammar", "score_grammar"),
    "vocabulary": ("vocabulary", "score_vocabulary"),
    "fluency": ("fluency", "score_fluency"),
}


class AnnotationError(ValueError):
    pass


@dataclass
class ParsedRecord:
    index: int
    source_file: str
    raw: dict[str, Any]
    audio: str | None = None
    transcript: str | None = None
    language: str | None = None
    speaker_id: str | None = None
    reference_text: str | None = None
    scores: dict[str, float] | None = None
    phoneme_labels: Any = None
    dialogue: Any = None
    evaluation: Any = None
    errors: list[str] = field(default_factory=list)


def _rows_from_bytes(rel_path: str, data: bytes) -> list[dict[str, Any]]:
    if len(data) > MAX_ANNOTATION_BYTES:
        raise AnnotationError(f"{rel_path}: annotation file larger than {MAX_ANNOTATION_BYTES} bytes")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise AnnotationError(f"{rel_path}: not valid UTF-8") from exc
    ext = PurePosixPath(rel_path).suffix.lower()
    rows: list[dict[str, Any]]
    if ext == ".csv":
        reader = csv.DictReader(io.StringIO(text))
        if not reader.fieldnames:
            raise AnnotationError(f"{rel_path}: CSV has no header row")
        rows = [dict(r) for r in reader]
    elif ext == ".json":
        try:
            obj = json.loads(text)
        except json.JSONDecodeError as exc:
            raise AnnotationError(f"{rel_path}: invalid JSON ({exc.msg})") from exc
        if isinstance(obj, dict) and isinstance(obj.get("records"), list):
            obj = obj["records"]
        if not isinstance(obj, list) or not all(isinstance(r, dict) for r in obj):
            raise AnnotationError(f"{rel_path}: JSON must be a list of objects (or {{'records': [...]}})")
        rows = obj
    elif ext == ".jsonl":
        rows = []
        for n, line in enumerate(text.splitlines(), 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError as exc:
                raise AnnotationError(f"{rel_path}: invalid JSON on line {n}") from exc
            if not isinstance(row, dict):
                raise AnnotationError(f"{rel_path}: line {n} is not an object")
            rows.append(row)
    elif ext == ".txt":
        rows = []
        for n, line in enumerate(text.splitlines(), 1):
            if not line.strip():
                continue
            parts = line.split("\t")
            if len(parts) != 2:
                raise AnnotationError(f"{rel_path}: line {n} must be 'audio_path<TAB>transcript'")
            rows.append({"audio": parts[0].strip(), "transcript": parts[1].strip()})
    else:
        raise AnnotationError(f"{rel_path}: unsupported annotation format {ext!r}")
    if len(rows) > MAX_ROWS:
        raise AnnotationError(f"{rel_path}: more than {MAX_ROWS} rows")
    return rows


def _pick(row: dict[str, Any], canonical: str) -> Any:
    lowered = {str(k).strip().lower(): v for k, v in row.items()}
    for alias in _ALIASES[canonical]:
        if alias in lowered and lowered[alias] not in (None, ""):
            return lowered[alias]
    return None


def _maybe_json(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value
    return value


def parse_annotation_bytes(rel_path: str, data: bytes, *, start_index: int = 0) -> list[ParsedRecord]:
    out: list[ParsedRecord] = []
    for i, raw in enumerate(_rows_from_bytes(rel_path, data)):
        rec = ParsedRecord(index=start_index + i, source_file=rel_path, raw=raw)
        audio = _pick(raw, "audio")
        rec.audio = str(audio).strip().replace("\\", "/") if audio is not None else None
        for key in ("transcript", "language", "speaker_id", "reference_text"):
            v = _pick(raw, key)
            setattr(rec, key, str(v).strip() if v is not None else None)
        rec.phoneme_labels = _maybe_json(_pick(raw, "phoneme_labels"))
        rec.dialogue = _maybe_json(_pick(raw, "dialogue"))
        rec.evaluation = _maybe_json(_pick(raw, "evaluation"))
        dims = {d: _pick(raw, d) for d in rubric.DIMENSIONS}
        if any(v is not None for v in dims.values()):
            try:
                rec.scores = {d: float(v) for d, v in dims.items() if v is not None}
            except (TypeError, ValueError):
                rec.scores = None
                rec.errors.append("scores must be numbers")
        out.append(rec)
    return out


def _lang(code: str | None) -> str | None:
    return code.strip().lower().replace("_", "-").split("-")[0] if code and code.strip() else None


def validate_record(rec: ParsedRecord, *, task: TrainingTaskType, declared_language: str,
                    audio_ok: dict[str, str | None]) -> list[str]:
    """audio_ok: {relative_audio_path: None if valid else error code/message}. Returns ALL errors."""
    errs = list(rec.errors)
    if not rec.audio:
        errs.append("missing audio path")
    else:
        p = PurePosixPath(rec.audio)
        if p.is_absolute() or ".." in p.parts:
            errs.append("audio path must be relative and inside the package")
        elif rec.audio not in audio_ok:
            errs.append(f"audio file not found in package: {rec.audio}")
        elif audio_ok[rec.audio] is not None:
            errs.append(f"audio file invalid: {audio_ok[rec.audio]}")

    rl, dl = _lang(rec.language), _lang(declared_language)
    if not dl:
        errs.append("dataset language not declared")
    if rl and dl and rl != dl:
        errs.append(f"record language '{rec.language}' differs from dataset language '{declared_language}'")
    if rec.speaker_id and len(rec.speaker_id) > 200:
        errs.append("speaker_id too long")

    schema = SCHEMA_FOR_TASK[task]
    if task in (TrainingTaskType.ASR, TrainingTaskType.SPEAKING_SCORING):
        if not rec.transcript:
            errs.append("missing transcript")
        elif len(rec.transcript) > MAX_TRANSCRIPT_CHARS:
            errs.append(f"transcript longer than {MAX_TRANSCRIPT_CHARS} characters")
    if schema == "scores":
        if rec.scores is None:
            errs.append("missing rubric scores")
        else:
            try:
                rubric.validate_scores(rec.scores)
            except rubric.RubricError as exc:
                errs.append(f"invalid scores: {exc}")
    if schema == "pronunciation_labels":
        if not rec.reference_text:
            errs.append("missing reference_text")
        if not isinstance(rec.phoneme_labels, list) or not rec.phoneme_labels:
            errs.append("phoneme_labels must be a non-empty list")
    if schema == "dialogue":
        if not isinstance(rec.dialogue, list) or not rec.dialogue or not all(
            isinstance(t, dict) and t.get("text") for t in rec.dialogue
        ):
            errs.append("dialogue must be a non-empty list of turns with text")
        if not isinstance(rec.evaluation, dict) or not rec.evaluation:
            errs.append("missing human evaluation (non-empty object)")
    return errs
