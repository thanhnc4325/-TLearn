"""JSON-sidecar persistence for the experimental pronunciation result,
keyed by submission ID -- NOT a database column. No migration or schema
change was approved for this prototype (see
SPEAKING_PRONUNCIATION_DEMO_REPORT.md), so results live on the same
uploads volume the audio files already use (via storage_service), under a
dedicated subdirectory, one JSON file per submission. Deliberately kept
separate from SpeakingSubmission.evaluation (Gemini's strictly-validated
rubric JSONB column) -- never written into that column."""

import json
import uuid

from app.services.storage_service import storage_service

_RESULT_DIR = "speaking_pronunciation"


def _relative_path(submission_id: uuid.UUID) -> str:
    return f"{_RESULT_DIR}/{submission_id}.json"


def save_pronunciation_result(submission_id: uuid.UUID, result: dict) -> None:
    storage_service.save_bytes(
        _RESULT_DIR, f"{submission_id}.json", json.dumps(result).encode("utf-8")
    )


def load_pronunciation_result(submission_id: uuid.UUID) -> dict | None:
    relative_path = _relative_path(submission_id)
    if not storage_service.exists(relative_path):
        return None
    try:
        return json.loads(storage_service.read_bytes(relative_path).decode("utf-8"))
    except (ValueError, OSError):
        return None
