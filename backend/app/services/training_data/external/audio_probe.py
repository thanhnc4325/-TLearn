"""Audio integrity/format validation for External Dataset Import.

Supported formats are exactly those validated here AND covered by tests: WAV (PCM, stdlib `wave`),
FLAC and MP3 (header magic must match the extension, then `ffprobe` metadata and a full
`ffmpeg` decode must succeed). Anything else is rejected, never "accepted unchecked".
"""

import json
import subprocess
import wave
from dataclasses import dataclass
from pathlib import Path

SUPPORTED_AUDIO_EXTENSIONS = frozenset({".wav", ".flac", ".mp3"})
MIN_SAMPLE_RATE = 8000
MAX_DURATION_SECONDS = 600.0
_TIMEOUT = 60


class AudioInvalid(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class AudioInfo:
    format: str
    duration_s: float
    sample_rate: int
    channels: int


def _detect_format(head: bytes) -> str | None:
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "wav"
    if head[:4] == b"fLaC":
        return "flac"
    if head[:3] == b"ID3" or (len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0):
        return "mp3"
    return None


def _ffmpeg_validate(path: Path) -> dict:
    try:
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
             "stream=codec_name,sample_rate,channels:format=duration", "-of", "json", str(path)],
            capture_output=True, timeout=_TIMEOUT, check=True,
        )
        decode = subprocess.run(
            ["ffmpeg", "-v", "error", "-i", str(path), "-f", "null", "-"],
            capture_output=True, timeout=_TIMEOUT,
        )
    except FileNotFoundError as exc:
        raise AudioInvalid("tool_missing", "ffmpeg/ffprobe not available to validate this format") from exc
    except subprocess.TimeoutExpired as exc:
        raise AudioInvalid("timeout", "audio validation timed out") from exc
    except subprocess.CalledProcessError as exc:
        raise AudioInvalid("unreadable", "audio could not be read") from exc
    if decode.returncode != 0 or decode.stderr.strip():
        raise AudioInvalid("corrupt", "audio failed a full decode (corrupt or truncated)")
    info = json.loads(probe.stdout or b"{}")
    if not info.get("streams"):
        raise AudioInvalid("no_audio_stream", "no audio stream found")
    return info


def probe_audio(path: Path, *, declared_extension: str | None = None) -> AudioInfo:
    path = Path(path)
    ext = (declared_extension or path.suffix).lower()
    if ext not in SUPPORTED_AUDIO_EXTENSIONS:
        raise AudioInvalid("unsupported_format", f"unsupported audio extension {ext!r}")
    try:
        with open(path, "rb") as f:
            head = f.read(16)
    except OSError as exc:
        raise AudioInvalid("unreadable", "audio file cannot be opened") from exc
    detected = _detect_format(head)
    if detected is None or f".{detected}" != ext:
        raise AudioInvalid("format_mismatch", f"content looks like {detected or 'unknown'}, extension is {ext}")

    if detected == "wav":
        try:
            with wave.open(str(path), "rb") as w:
                frames, rate, channels = w.getnframes(), w.getframerate(), w.getnchannels()
                if frames <= 0 or rate <= 0:
                    raise AudioInvalid("empty_audio", "WAV contains no audio frames")
                w.readframes(min(frames, 4096))  # touch the data chunk
                duration = frames / rate
        except (wave.Error, EOFError) as exc:
            raise AudioInvalid("corrupt", f"invalid or non-PCM WAV: {exc}") from exc
    else:
        info = _ffmpeg_validate(path)
        stream = info["streams"][0]
        try:
            rate, channels = int(stream["sample_rate"]), int(stream["channels"])
            duration = float(info["format"]["duration"])
        except (KeyError, ValueError, TypeError) as exc:
            raise AudioInvalid("no_metadata", "audio metadata incomplete") from exc

    if duration <= 0:
        raise AudioInvalid("empty_audio", "audio has zero duration")
    if duration > MAX_DURATION_SECONDS:
        raise AudioInvalid("too_long", f"duration {duration:.1f}s exceeds {MAX_DURATION_SECONDS:.0f}s")
    if rate < MIN_SAMPLE_RATE:
        raise AudioInvalid("sample_rate_too_low", f"sample rate {rate} Hz < {MIN_SAMPLE_RATE}")
    return AudioInfo(format=detected, duration_s=round(duration, 3), sample_rate=rate, channels=channels)
