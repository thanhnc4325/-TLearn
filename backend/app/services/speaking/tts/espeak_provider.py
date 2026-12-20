"""espeak-ng TTS provider — the license-safe default chosen for AI
Speaking Partner Phase 3 (see AI_CENTER_IMPLEMENTATION_PLAN.md §4.1): a
subprocess call to the external `espeak-ng` binary (installed via apt in
the Dockerfile), exactly the same pattern this project already uses for
`ffmpeg` in `speaking/audio_processing.py` — never a Python package import
of espeak-ng or anything that embeds its GPL-3.0 code into this process.
Voice quality is noticeably synthetic/robotic compared to neural TTS
(Piper/Kokoro, both evaluated and rejected for Phase 3 specifically on
licensing grounds, not quality) — a known, accepted trade-off for license
safety, not an oversight.

Runs the blocking subprocess in a thread (via asyncio.to_thread), same
reasoning as audio_processing.py's ffmpeg call: never blocks the worker's
event loop."""

import asyncio
import subprocess
import tempfile
from pathlib import Path

from app.services.speaking.tts.tts_provider import TtsError, TtsProvider

ESPEAK_TIMEOUT_SECONDS = 20
DEFAULT_VOICE = "en-us"
DEFAULT_SPEED_WPM = 160  # espeak-ng default is 175 wpm; slightly slower reads clearer for learners


def _run_espeak_sync(text: str, *, voice: str, speed_wpm: int) -> bytes:
    with tempfile.TemporaryDirectory() as tmp_dir:
        output_path = Path(tmp_dir) / "output.wav"
        try:
            subprocess.run(
                [
                    "espeak-ng",
                    "-v",
                    voice,
                    "-s",
                    str(speed_wpm),
                    "-w",
                    str(output_path),
                    text,
                ],
                check=True,
                capture_output=True,
                timeout=ESPEAK_TIMEOUT_SECONDS,
            )
        except subprocess.CalledProcessError as exc:
            stderr = exc.stderr.decode("utf-8", errors="replace") if exc.stderr else ""
            raise TtsError(f"espeak-ng failed (exit {exc.returncode}): {stderr[-500:]}") from exc
        except subprocess.TimeoutExpired as exc:
            raise TtsError(f"espeak-ng timed out after {ESPEAK_TIMEOUT_SECONDS}s") from exc
        except FileNotFoundError as exc:
            raise TtsError("espeak-ng binary not found") from exc

        if not output_path.exists():
            raise TtsError("espeak-ng did not produce an output file")
        data = output_path.read_bytes()
        if not data:
            raise TtsError("espeak-ng produced an empty audio file")
        return data


class EspeakTtsProvider(TtsProvider):
    def __init__(self, *, voice: str = DEFAULT_VOICE, speed_wpm: int = DEFAULT_SPEED_WPM) -> None:
        self._voice = voice
        self._speed_wpm = speed_wpm

    async def synthesize(self, text: str) -> bytes:
        stripped = text.strip()
        if not stripped:
            raise TtsError("Cannot synthesize empty text")
        return await asyncio.to_thread(
            _run_espeak_sync, stripped, voice=self._voice, speed_wpm=self._speed_wpm
        )


_provider: EspeakTtsProvider | None = None


def get_tts_provider() -> TtsProvider:
    """Production singleton factory -- mirrors `get_ollama_chat_provider()`'s
    role exactly. The ONE place that decides which `TtsProvider`
    implementation is active; swapping engines later means changing only
    this function's body, never any call site."""
    global _provider
    if _provider is None:
        _provider = EspeakTtsProvider()
    return _provider
