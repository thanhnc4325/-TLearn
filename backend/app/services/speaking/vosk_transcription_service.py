"""Vosk speech-to-text — CPU-bound, synchronous (Vosk's Python binding has
no async variant, it's a thin ctypes wrapper over the C++ Kaldi engine), so
transcription runs via asyncio.to_thread, same reasoning as ffmpeg above.

Model lifecycle: `Model(path)` loading is the expensive part (reads the
whole model into memory) — loaded once per worker process (module-level
singleton, lazy on first use), never per-request/per-submission.
`KaldiRecognizer` instances are cheap and created fresh per transcription.

IMPORTANT: this only produces a word-recognition transcript with Vosk's own
confidence score per word. It is NOT a pronunciation/accent/intonation
assessment — Vosk exposes no phoneme-level or acoustic scoring, only "how
confident the recognizer was in the word it picked." Callers must not
present this as pronunciation accuracy (see speaking_evaluation_service.py
for how the confidence signal is used — as a hedged hint only)."""

import asyncio
import io
import json
import wave
from dataclasses import dataclass

from app.core.config import get_settings

LOW_CONFIDENCE_THRESHOLD = 0.5


class VoskTranscriptionError(Exception):
    """Raised for any Vosk/model failure — one clear error type for callers
    to catch, never a raw vosk/ctypes exception."""


@dataclass
class TranscriptWord:
    word: str
    start: float
    end: float
    confidence: float


@dataclass
class TranscriptResult:
    text: str
    words: list[TranscriptWord]

    @property
    def low_confidence_words(self) -> list[str]:
        return [w.word for w in self.words if w.confidence < LOW_CONFIDENCE_THRESHOLD]


_model = None  # vosk.Model, lazy-loaded once per worker process


def _get_model():
    global _model
    if _model is None:
        from vosk import Model  # imported lazily so `api` never needs vosk installed

        settings = get_settings()
        _model = Model(settings.vosk_model_path)
    return _model


def _extract_words(result: dict) -> list[TranscriptWord]:
    return [
        TranscriptWord(
            word=w["word"], start=w["start"], end=w["end"], confidence=w.get("conf", 0.0)
        )
        for w in result.get("result", [])
    ]


def _transcribe_sync(wav_bytes: bytes, grammar: list[str] | None = None) -> TranscriptResult:
    from vosk import KaldiRecognizer

    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            if wf.getnchannels() != 1 or wf.getsampwidth() != 2:
                raise VoskTranscriptionError(
                    "Audio must be normalized to mono 16-bit PCM before transcription "
                    f"(got {wf.getnchannels()} channel(s), {wf.getsampwidth() * 8}-bit)."
                )

            model = _get_model()
            # `grammar` (D9 challenge check only) restricts the recogniser to a closed vocabulary; the speaking pipeline never passes it
            recognizer = KaldiRecognizer(model, wf.getframerate(), json.dumps([*grammar, "[unk]"])) if grammar else KaldiRecognizer(model, wf.getframerate())
            recognizer.SetWords(True)

            text_parts: list[str] = []
            words: list[TranscriptWord] = []
            while True:
                data = wf.readframes(4000)
                if not data:
                    break
                if recognizer.AcceptWaveform(data):
                    chunk = json.loads(recognizer.Result())
                    if chunk.get("text"):
                        text_parts.append(chunk["text"])
                    words.extend(_extract_words(chunk))

            final = json.loads(recognizer.FinalResult())
            if final.get("text"):
                text_parts.append(final["text"])
            words.extend(_extract_words(final))

        return TranscriptResult(text=" ".join(p for p in text_parts if p), words=words)
    except VoskTranscriptionError:
        raise
    except Exception as exc:
        raise VoskTranscriptionError(f"Vosk transcription failed: {exc}") from exc


async def transcribe(wav_bytes: bytes, grammar: list[str] | None = None) -> TranscriptResult:
    return await asyncio.to_thread(_transcribe_sync, wav_bytes, grammar)
