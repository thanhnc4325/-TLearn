"""Top-level entry point for the experimental pronunciation-scoring stage
(LOCAL-PRONUNCIATION-PROTOTYPE) -- the one function pipeline.py calls.
Never raises: every failure mode (missing reference text, missing
dependencies, a model/alignment failure, an unexpected exception) is
reported as a `status` field in the returned dict, so the caller never
needs anything beyond a defensive try/except as a second line of defense.
Never fabricates a score -- any condition this function cannot confidently
score produces a status other than "ok", with no numeric result attached."""

import logging
from dataclasses import asdict

from app.services.speaking.pronunciation.base import (
    PronunciationDependenciesUnavailableError,
    PronunciationEngineError,
)
from app.services.speaking.pronunciation.factory import get_pronunciation_engine

logger = logging.getLogger("tlearn.speaking_pronunciation")

EXPERIMENTAL_NOTE = (
    "Experimental — chưa được kiểm định bằng người chấm. Điểm số này là kết "
    "quả thử nghiệm từ mô hình AI, CHƯA được xác thực là chính xác so với "
    "đánh giá phát âm của con người."
)


def score_pronunciation(
    *, wav_bytes: bytes, reference_text: str | None, audio_passed_silence_check: bool
) -> dict:
    if not reference_text or not reference_text.strip():
        return {
            "status": "insufficient_data",
            "reason": "no_reference_text",
            "note": EXPERIMENTAL_NOTE,
        }

    engine = get_pronunciation_engine()

    try:
        alignment = engine.align(wav_bytes, reference_text)
    except PronunciationDependenciesUnavailableError as exc:
        logger.warning("Pronunciation scoring skipped: dependencies unavailable (%s)", exc)
        return {
            "status": "dependencies_unavailable",
            "reason": str(exc),
            "note": EXPERIMENTAL_NOTE,
        }
    except PronunciationEngineError as exc:
        logger.warning("Pronunciation alignment could not be computed: %s", exc)
        return {
            "status": "insufficient_data",
            "reason": f"alignment_failed: {exc}",
            "note": EXPERIMENTAL_NOTE,
        }
    except Exception as exc:  # noqa: BLE001 — must never crash the worker
        logger.exception("Unexpected error during pronunciation alignment")
        return {"status": "error", "reason": str(exc), "note": EXPERIMENTAL_NOTE}

    try:
        phoneme_payload = asdict(engine.score_phonemes(wav_bytes))
    except Exception as exc:  # noqa: BLE001 — phoneme failure must not block the alignment result
        logger.warning("Pronunciation phoneme scoring failed: %s", exc)
        phoneme_payload = None

    # Stage 1 found torchaudio's pitch detector reports a false "fully
    # voiced" result on pure digital silence (see
    # SPEAKING_STAGE1_FEASIBILITY_REPORT.md section 6) -- prosody is only
    # ever attempted on audio that already passed the existing RMS gate.
    prosody_payload = None
    if audio_passed_silence_check:
        try:
            prosody_payload = asdict(engine.analyze_prosody(wav_bytes))
        except Exception as exc:  # noqa: BLE001
            logger.warning("Prosody analysis failed: %s", exc)
            prosody_payload = None

    return {
        "status": "ok",
        "reference_text": reference_text,
        "alignment": asdict(alignment),
        "phoneme": phoneme_payload,
        "prosody": prosody_payload,
        "note": EXPERIMENTAL_NOTE,
    }
