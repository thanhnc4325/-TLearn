"""Unit tests for vosk_transcription_service — vosk.Model/KaldiRecognizer are
always mocked; no real Vosk model is loaded/downloaded for these tests."""

import io
import json
import wave
from unittest.mock import MagicMock, patch

import pytest

from app.services.speaking import vosk_transcription_service as svc
from app.services.speaking.vosk_transcription_service import (
    LOW_CONFIDENCE_THRESHOLD,
    TranscriptResult,
    TranscriptWord,
    VoskTranscriptionError,
    transcribe,
)


def _make_wav_bytes(*, n_channels: int = 1, sampwidth: int = 2, framerate: int = 16000,
                     n_frames: int = 4000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(n_channels)
        wf.setsampwidth(sampwidth)
        wf.setframerate(framerate)
        wf.writeframes(b"\x00\x00" * n_frames * n_channels)
    return buf.getvalue()


@pytest.fixture(autouse=True)
def _reset_model_singleton():
    svc._model = None
    yield
    svc._model = None


def _fake_kaldi_recognizer(*, final_result: dict):
    recognizer = MagicMock()
    recognizer.AcceptWaveform.return_value = False
    recognizer.Result.return_value = json.dumps({})
    recognizer.FinalResult.return_value = json.dumps(final_result)
    return recognizer


async def test_transcribe_returns_text_and_words_with_timestamps_and_confidence() -> None:
    wav_bytes = _make_wav_bytes()
    final_result = {
        "text": "hello world",
        "result": [
            {"word": "hello", "start": 0.0, "end": 0.4, "conf": 0.95},
            {"word": "world", "start": 0.5, "end": 0.9, "conf": 0.88},
        ],
    }
    recognizer = _fake_kaldi_recognizer(final_result=final_result)

    with patch("vosk.Model", return_value=MagicMock()), patch(
        "vosk.KaldiRecognizer", return_value=recognizer
    ):
        result = await transcribe(wav_bytes)

    assert result.text == "hello world"
    assert len(result.words) == 2
    assert result.words[0] == TranscriptWord(word="hello", start=0.0, end=0.4, confidence=0.95)
    assert result.words[1].confidence == 0.88


async def test_transcribe_rejects_non_mono_audio() -> None:
    stereo_wav = _make_wav_bytes(n_channels=2)

    with pytest.raises(VoskTranscriptionError, match="mono"):
        await transcribe(stereo_wav)


async def test_transcribe_rejects_non_16bit_audio() -> None:
    wide_wav = _make_wav_bytes(sampwidth=4)

    with pytest.raises(VoskTranscriptionError, match="16-bit|bit"):
        await transcribe(wide_wav)


async def test_transcribe_wraps_unexpected_errors() -> None:
    wav_bytes = _make_wav_bytes()

    with patch("vosk.Model", return_value=MagicMock()), patch(
        "vosk.KaldiRecognizer", side_effect=RuntimeError("boom")
    ):
        with pytest.raises(VoskTranscriptionError, match="Vosk transcription failed"):
            await transcribe(wav_bytes)


async def test_model_is_loaded_once_and_reused_across_transcriptions() -> None:
    wav_bytes = _make_wav_bytes()
    recognizer = _fake_kaldi_recognizer(final_result={"text": "", "result": []})

    with patch("vosk.Model", return_value=MagicMock()) as mock_model_cls, patch(
        "vosk.KaldiRecognizer", return_value=recognizer
    ):
        await transcribe(wav_bytes)
        await transcribe(wav_bytes)

    mock_model_cls.assert_called_once()


def test_low_confidence_words_filters_below_threshold() -> None:
    result = TranscriptResult(
        text="hello world",
        words=[
            TranscriptWord(word="hello", start=0.0, end=0.4, confidence=0.95),
            TranscriptWord(
                word="world", start=0.5, end=0.9, confidence=LOW_CONFIDENCE_THRESHOLD - 0.01
            ),
        ],
    )

    assert result.low_confidence_words == ["world"]
