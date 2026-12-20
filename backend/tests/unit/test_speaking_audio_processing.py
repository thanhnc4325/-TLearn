"""Unit tests for audio_processing (ffmpeg normalization) — subprocess.run is
always mocked; no real ffmpeg binary is invoked."""

import struct
import subprocess
import wave
from io import BytesIO
from unittest.mock import patch

import pytest

from app.services.speaking.audio_processing import (
    AudioProcessingError,
    SilentAudioError,
    _compute_normalized_rms,
    normalize_to_wav,
    validate_normalized_audio,
    wav_duration_seconds,
)


def _make_wav_bytes(*, n_channels: int = 1, sampwidth: int = 2, framerate: int = 16000,
                     n_frames: int = 16000) -> bytes:
    buf = BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(n_channels)
        wf.setsampwidth(sampwidth)
        wf.setframerate(framerate)
        wf.writeframes(b"\x00\x00" * n_frames * n_channels)
    return buf.getvalue()


def _make_wav_from_samples(samples: list[int], *, framerate: int = 16000) -> bytes:
    """Builds a mono 16-bit PCM WAV from explicit int16 sample values —
    used to construct known-RMS fixtures (silent, quiet, loud) without
    depending on any real audio file or ffmpeg."""
    buf = BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(framerate)
        wf.writeframes(struct.pack(f"<{len(samples)}h", *samples))
    return buf.getvalue()


async def test_normalize_to_wav_returns_ffmpeg_output_bytes() -> None:
    expected_wav = _make_wav_bytes()

    def fake_run(cmd, **kwargs):
        # ffmpeg's output path is the last arg; write valid WAV bytes there
        output_path = cmd[-1]
        with open(output_path, "wb") as f:
            f.write(expected_wav)
        return subprocess.CompletedProcess(cmd, 0)

    with patch("subprocess.run", side_effect=fake_run) as mock_run:
        result = await normalize_to_wav(b"fake-input-bytes")

    assert result == expected_wav
    args = mock_run.call_args[0][0]
    assert args[0] == "ffmpeg"
    assert "-ar" in args and "16000" in args
    assert "-ac" in args and "1" in args


async def test_normalize_to_wav_raises_on_ffmpeg_process_error() -> None:
    def fake_run(cmd, **kwargs):
        raise subprocess.CalledProcessError(
            returncode=1, cmd=cmd, stderr=b"invalid data found when processing input"
        )

    with patch("subprocess.run", side_effect=fake_run):
        with pytest.raises(AudioProcessingError, match="ffmpeg failed"):
            await normalize_to_wav(b"not-real-audio")


async def test_normalize_to_wav_raises_on_timeout() -> None:
    def fake_run(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=30)

    with patch("subprocess.run", side_effect=fake_run):
        with pytest.raises(AudioProcessingError, match="timed out"):
            await normalize_to_wav(b"data")


async def test_normalize_to_wav_raises_when_binary_missing() -> None:
    with patch("subprocess.run", side_effect=FileNotFoundError()):
        with pytest.raises(AudioProcessingError, match="ffmpeg binary not found"):
            await normalize_to_wav(b"data")


def test_wav_duration_seconds_computes_from_frames_and_rate() -> None:
    wav_bytes = _make_wav_bytes(framerate=16000, n_frames=32000)

    duration = wav_duration_seconds(wav_bytes)

    assert duration == pytest.approx(2.0)


# --- validate_normalized_audio / _compute_normalized_rms (LOCAL-SPEAKUP-P0-FIX) ----------


def test_compute_normalized_rms_is_zero_for_digital_silence() -> None:
    wav_bytes = _make_wav_from_samples([0] * 32000)

    assert _compute_normalized_rms(wav_bytes) == 0.0


def test_compute_normalized_rms_is_nonzero_for_a_real_signal() -> None:
    # A simple constant-amplitude square-ish signal at ~30% full scale --
    # not meant to resemble real speech, just to have a known, clearly
    # non-silent RMS to assert against.
    samples = [10000, -10000] * 16000
    wav_bytes = _make_wav_from_samples(samples)

    rms = _compute_normalized_rms(wav_bytes)

    assert rms == pytest.approx(10000 / 32768.0, rel=1e-3)


def test_compute_normalized_rms_rejects_non_16bit_audio() -> None:
    wav_bytes = _make_wav_bytes(sampwidth=1, n_frames=100)

    with pytest.raises(AudioProcessingError, match="16-bit"):
        _compute_normalized_rms(wav_bytes)


def test_validate_normalized_audio_raises_silent_for_empty_audio() -> None:
    wav_bytes = _make_wav_from_samples([])

    with pytest.raises(SilentAudioError, match="empty or silent"):
        validate_normalized_audio(wav_bytes)


def test_validate_normalized_audio_raises_silent_for_digital_silence() -> None:
    wav_bytes = _make_wav_from_samples([0] * 32000)

    with pytest.raises(SilentAudioError, match="empty or silent"):
        validate_normalized_audio(wav_bytes)


def test_validate_normalized_audio_accepts_quiet_but_real_signal() -> None:
    """A quiet-but-genuine signal must NOT be rejected as silence -- only
    audio at or below the configured threshold is. This amplitude (±40,
    normalized rms ≈ 0.00122) sits comfortably above the default
    0.0005 threshold, standing in for a soft-but-real recording rather
    than true silence."""
    samples = [40, -40] * 16000
    wav_bytes = _make_wav_from_samples(samples)

    validate_normalized_audio(wav_bytes)  # must not raise


def test_validate_normalized_audio_respects_custom_threshold() -> None:
    samples = [40, -40] * 16000
    wav_bytes = _make_wav_from_samples(samples)

    # The same signal that passes the default threshold must be rejected
    # against a stricter, explicitly-overridden one.
    with pytest.raises(SilentAudioError):
        validate_normalized_audio(wav_bytes, silence_rms_threshold=0.01)


def test_validate_normalized_audio_raises_generic_error_for_undecodable_bytes() -> None:
    with pytest.raises(AudioProcessingError, match="Could not read normalized audio"):
        validate_normalized_audio(b"this is not a wav file at all")
