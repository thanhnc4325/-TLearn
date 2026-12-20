"""Shared plumbing for the training-data routers: domain errors -> HTTP, paging limits, audio response.

Error bodies go through the app's HTTPException handler, i.e. `{"message": <string>, "code": "http_error"}`
(the frontend `apiClient` shows `message`). Database integrity errors (the triggers) are mapped to a
generic 409 so no SQL or schema detail ever reaches the client.
"""

import logging
from pathlib import Path

from fastapi import HTTPException
from fastapi.responses import FileResponse
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.ai.model_registry.lifecycle import TransitionError
from app.services.evaluation.rubric import RubricError
from app.services.training_data.audio_store import media_type_for
from app.services.training_data.domain import DomainError

logger = logging.getLogger("tlearn.training_data")

_STATUS = {
    "not_found": 404, "not_assigned": 404, "forbidden": 403, "admin_required": 403, "policy_not_found": 404, "self_approval_forbidden": 403,
    "confirmation_mismatch": 422, "blocked_for_activation": 422, "legal_review_required": 422,
    "too_large": 413, "unsupported_type": 415,
    "empty_upload": 422, "audio_invalid": 422, "too_long": 422,
    # input problems (the request itself is wrong)
    "metadata_required": 422, "fields_required": 422, "bad_recording_count": 422, "reference_text_required": 422,
    "deadline_in_past": 422, "not_a_teacher": 422, "reason_required": 422, "license_required": 422,
    "confirmation_required": 422, "bad_ratios": 422, "bad_decision": 422, "policy_mismatch": 422,
    # state conflict (not an input problem): the sample no longer accepts teacher edits (WP-B1.1)
    "sample_not_editable": 409,
    # Round 14: adult verification (decision D) and two-Teacher gold review (decision B)
    "method_required": 422, "evidence_ref_required": 422, "synthetic_not_allowed": 403, "staff_only": 403,
    "invalid_criteria": 422, "authorization_required": 422, "teacher_required": 403, "own_recording": 403, "not_independent": 403,
    "already_reviewed": 409, "review_complete": 409, "not_adjudicable": 409,
    # E2E (2026-12-09): Teacher participation consent for the AI data-labelling programme
    "labeling_consent_required": 403, "labeling_consent_unavailable": 503, "consent_granted": 409,
}


def http_error(exc: DomainError | TransitionError) -> HTTPException:
    return HTTPException(status_code=_STATUS.get(exc.code, 409), detail=exc.message)


async def call(db: AsyncSession, coro):  # noqa: ANN001, ANN201
    """Await a service call, turning domain/DB-guard errors into clean HTTP errors."""
    try:
        return await coro
    except (DomainError, TransitionError) as exc:
        raise http_error(exc) from exc
    except RubricError as exc:  # invalid scores are an input problem, never a 500
        raise HTTPException(status_code=422, detail=f"Điểm không hợp lệ: {exc}") from exc
    except DBAPIError as exc:
        await db.rollback()
        logger.warning("training-data integrity rule refused an operation: %s", type(exc.orig).__name__)
        raise HTTPException(status_code=409, detail="Thao tác bị từ chối bởi quy tắc toàn vẹn dữ liệu.") from exc


def audio_response(path: Path) -> FileResponse:
    return FileResponse(path, media_type=media_type_for(path),
                        headers={"Cache-Control": "no-store", "Content-Disposition": "inline"})
