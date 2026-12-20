"""Real (tiny, synthetic) audio bytes for tests that go through the upload validator.

WAV is built with the stdlib; WebM/OGG are produced once per process with the same ffmpeg the app uses. Content is a
generated sine tone -- no recording of any person is involved.
"""
from __future__ import annotations

import functools
import io
import math
import struct
import subprocess
import tempfile
import wave
from pathlib import Path


def wav_bytes(seconds: float = 1.0, *, rate: int = 16000, freq: float = 440.0, amplitude: int = 8000) -> bytes:
    n = int(seconds * rate)
    frames = b"".join(struct.pack("<h", int(amplitude * math.sin(2 * math.pi * freq * i / rate))) for i in range(n))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(frames)
    return buf.getvalue()


@functools.lru_cache(maxsize=None)
def _encoded(ext: str, seconds: float) -> bytes:
    codec = {"webm": ["-c:a", "libopus"], "ogg": ["-c:a", "libvorbis"]}[ext]
    with tempfile.TemporaryDirectory() as tmp:
        src, dst = Path(tmp) / "in.wav", Path(tmp) / f"out.{ext}"
        src.write_bytes(wav_bytes(seconds))
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(src), *codec, str(dst)], check=True, capture_output=True, timeout=60)
        return dst.read_bytes()


def valid_audio(ext: str = "webm", seconds: float = 1.0) -> bytes:
    return wav_bytes(seconds) if ext == "wav" else _encoded(ext, seconds)
