"""ffmpeg-based audio normalization — bridges whatever the browser actually
sent (WebM/Opus, OGG, WAV, ...) into mono 16-bit PCM WAV at 16kHz, which is
the only format Vosk accepts. Runs the blocking ffmpeg subprocess in a
thread (via asyncio.to_thread) so it never blocks the worker's event loop —
the worker runs several jobs concurrently (arq max_jobs=5) and this must not
stall the others."""

import asyncio
import io
import struct
import subprocess
import tempfile
import wave
from pathlib import Path

from app.core.config import get_settings

FFMPEG_TIMEOUT_SECONDS = 30


class AudioProcessingError(Exception):
    """Raised for any ffmpeg failure (bad input, missing binary, timeout) —
    one clear error type for callers to catch, never a raw subprocess/OS
    exception."""


class SilentAudioError(AudioProcessingError):
    """Raised specifically when the normalized audio has no meaningful
    signal (empty, or RMS below the configured threshold) — distinguished
    from a generic decode/format failure so a caller (pipeline.py) can give
    the student a specific "recording was silent" message rather than a
    generic processing-failed one. Audio-level, independent of whatever
    Vosk later does or doesn't recognize — see
    pipeline.py's module docstring for why both checks exist."""


def _run_ffmpeg_sync(input_bytes: bytes) -> bytes:
    with tempfile.TemporaryDirectory() as tmp_dir:
        input_path = Path(tmp_dir) / "input"
        output_path = Path(tmp_dir) / "output.wav"
        input_path.write_bytes(input_bytes)

        try:
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-i",
                    str(input_path),
                    "-ar",
                    "16000",
                    "-ac",
                    "1",
                    "-f",
                    "wav",
                    str(output_path),
                ],
                check=True,
                capture_output=True,
                timeout=FFMPEG_TIMEOUT_SECONDS,
            )
        except subprocess.CalledProcessError as exc:
            stderr = exc.stderr.decode("utf-8", errors="replace") if exc.stderr else ""
            raise AudioProcessingError(
                f"ffmpeg failed (exit {exc.returncode}): {stderr[-500:]}"
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise AudioProcessingError(
                f"ffmpeg timed out after {FFMPEG_TIMEOUT_SECONDS}s"
            ) from exc
        except FileNotFoundError as exc:
            raise AudioProcessingError("ffmpeg binary not found") from exc

        if not output_path.exists():
            raise AudioProcessingError("ffmpeg did not produce an output file")
        return output_path.read_bytes()


async def normalize_to_wav(input_bytes: bytes) -> bytes:
    """Returns mono 16-bit PCM WAV bytes at 16kHz. Never writes a persistent
    temp file — everything lives in a TemporaryDirectory that's cleaned up
    before this function returns, success or failure."""
    return await asyncio.to_thread(_run_ffmpeg_sync, input_bytes)


def wav_duration_seconds(wav_bytes: bytes) -> float:
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        frames = wf.getnframes()
        rate = wf.getframerate()
        return frames / float(rate) if rate else 0.0


def _compute_normalized_rms(wav_bytes: bytes) -> float:
    """RMS of the 16-bit PCM samples, normalized to [0, 1] by the int16
    full-scale value (32768) — operates only on `normalize_to_wav()`'s own
    output, which is always mono 16-bit PCM (ffmpeg's `-ar 16000 -ac 1`
    above), so sample width/channel count are already fixed by construction
    here, not re-detected per call. Pure stdlib (`wave` + `struct`) —
    deliberately not numpy, which is not currently a project dependency and
    is not justified for a single RMS pass over already-small (<=30s)
    audio; see this module's own FFMPEG_TIMEOUT_SECONDS/upload-size limits
    elsewhere in the Speaking pipeline for that duration bound."""
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        if wf.getsampwidth() != 2:
            raise AudioProcessingError(
                f"Expected 16-bit PCM audio, got sample width {wf.getsampwidth() * 8} bits"
            )
        n_frames = wf.getnframes()
        if n_frames == 0:
            return 0.0
        raw = wf.readframes(n_frames)

    sample_count = len(raw) // 2
    if sample_count == 0:
        return 0.0
    samples = struct.unpack(f"<{sample_count}h", raw[: sample_count * 2])
    sum_squares = sum(s * s for s in samples)
    rms = (sum_squares / sample_count) ** 0.5
    return rms / 32768.0


def validate_normalized_audio(
    wav_bytes: bytes, *, silence_rms_threshold: float | None = None
) -> None:
    """Up-front sanity check on `normalize_to_wav()`'s output, run *before*
    the expensive Vosk decode (see pipeline.py) — mirrors the role of a
    dedicated audio-validation stage in speech-assessment pipelines
    generally (an up-front RMS/duration check before any model runs).

    Catches empty/zero-frame audio and audio whose overall RMS is at or
    below `silence_rms_threshold` (default:
    `settings.speaking_silence_rms_threshold`, see config.py for the exact
    value and how it was calibrated) — digital silence or near-silence,
    regardless of what a downstream ASR engine might otherwise (as
    observed empirically) still produce for it. This is deliberately
    independent of, and runs before, `pipeline.py`'s own post-transcript
    empty/too-short checks: this function only knows about the *audio*
    signal, never about whether Vosk recognized any words — a quiet-but-
    real recording with actual speech energy must still reach Vosk and be
    judged on its own transcript, not rejected here.

    Raises `SilentAudioError` for empty/silent audio, or
    `AudioProcessingError` for any other malformed-WAV condition (e.g. an
    unexpected sample width, which should not happen given this is only
    ever called on `normalize_to_wav()`'s own output, but is still checked
    explicitly rather than assumed)."""
    try:
        rms = _compute_normalized_rms(wav_bytes)
    except AudioProcessingError:
        raise
    except (wave.Error, EOFError, struct.error) as exc:
        raise AudioProcessingError(f"Could not read normalized audio: {exc}") from exc

    threshold = (
        silence_rms_threshold
        if silence_rms_threshold is not None
        else get_settings().speaking_silence_rms_threshold
    )
    if rms <= threshold:
        raise SilentAudioError(
            f"Audio is empty or silent (rms={rms:.6f}, threshold={threshold:.6f})"
        )
