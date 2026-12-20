"""Process-wide singleton for the pronunciation engine, memoized so the
~1.56GB of models (see SPEAKING_STAGE1_FEASIBILITY_REPORT.md) is loaded at
most once per worker process, lazily on first actual use -- not at worker
startup, so a worker that never processes a reference-bound submission
never pays the load cost. Same `lru_cache`-singleton shape as
`get_vosk_transcription_service`/SpeakUp's own `factory.py` (read, not
copied) for the same reason."""

from functools import lru_cache

from app.core.config import get_settings
from app.services.speaking.pronunciation.engine import Wav2Vec2PronunciationEngine


@lru_cache
def get_pronunciation_engine() -> Wav2Vec2PronunciationEngine:
    settings = get_settings()
    return Wav2Vec2PronunciationEngine(
        model_name=settings.speech_pronunciation_model,
        model_revision=settings.speech_pronunciation_model_revision,
        device=settings.speech_pronunciation_device,
    )
