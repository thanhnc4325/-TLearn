"""Upload-time audio validation (Round 10).

The API used to check only the file extension and size, so any bytes named ``x.webm`` were accepted and failed later in
the worker. This module rejects non-audio at the door, with standard HTTP statuses:

* 413 payload too large            * 415 unsupported media (extension, client MIME, or signature does not match)
* 422 empty / corrupt / too short / too long audio

Trust model: the client MIME and the file name are *hints only*. The decision is made from the file's own signature and
from a real decode (``ffprobe`` for the stream facts, ``ffmpeg`` full decode for integrity). Nothing is stored, nothing
is repaired, and the error text never echoes file content or internal tool output.

``inspect_audio`` is synchronous (subprocess); async callers use ``validate_audio_upload`` which runs it in a thread.
The worker still validates again before processing (``audio_processing``) -- this is the first gate, not the only one.
"""

from __future__ import annotations

import asyncio
import json
import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from fastapi import HTTPException, status

from app.core.config import get_settings

SUPPORTED_EXTENSIONS = frozenset({"webm", "wav", "ogg"})
_PROBE_TIMEOUT = 15
_DECODE_TIMEOUT = 30
# Client-declared MIME is a hint: audio/* and the container types browsers actually send for MediaRecorder output
# (video/webm for an audio-only webm in some browsers) are fine; anything else is refused before we even look at bytes.
_ACCEPTED_MIME = re.compile(r"^(audio/[\w.+-]+|video/webm|application/ogg|application/octet-stream)(;.*)?$", re.I)
_TIME = re.compile(r"time=(\d+):(\d+):(\d+(?:\.\d+)?)")


class AudioRejected(Exception):
    """A refusal with a stable machine code, an HTTP status and a safe (Vietnamese) message."""

    def __init__(self, code: str, status_code: int, message: str) -> None:
        super().__init__(code)
        self.code = code
        self.status_code = status_code
        self.message = message

    def to_http(self) -> HTTPException:
        return HTTPException(status_code=self.status_code, detail=self.message)


@dataclass(frozen=True)
class AudioFacts:
    container: str  # webm | wav | ogg (from the signature, not from the name)
    codec: str
    duration_s: float
    sample_rate: int
    channels: int
    size_bytes: int


def detect_container(head: bytes) -> str | None:
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "wav"
    if head[:4] == b"OggS":
        return "ogg"
    if head[:4] == b"\x1a\x45\xdf\xa3":  # EBML header: WebM / Matroska
        return "webm"
    return None


def _run(cmd: list[str], timeout: int) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, timeout=timeout, check=False)


def inspect_audio(
    data: bytes,
    *,
    extension: str,
    content_type: str | None = None,
    max_bytes: int | None = None,
) -> AudioFacts:
    settings = get_settings()
    ext = (extension or "").lower().lstrip(".")
    if ext not in SUPPORTED_EXTENSIONS:
        raise AudioRejected("unsupported_extension", status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, "Chỉ hỗ trợ file âm thanh WebM, WAV hoặc OGG.")
    if content_type and not _ACCEPTED_MIME.match(content_type.strip()):
        raise AudioRejected("unsupported_mime", status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, "Loại file không phải âm thanh.")
    if not data:
        raise AudioRejected("empty_audio", status.HTTP_422_UNPROCESSABLE_ENTITY, "File âm thanh trống.")
    limit = max_bytes if max_bytes is not None else settings.max_audio_upload_size_mb * 1024 * 1024
    if len(data) > limit:
        raise AudioRejected("too_large", status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, f"File vượt quá giới hạn {limit // (1024 * 1024)}MB.")
    container = detect_container(data[:16])
    if container is None or container != ext:
        raise AudioRejected("signature_mismatch", status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, "Nội dung file không phải âm thanh đúng định dạng đã chọn.")

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / f"input.{ext}"
        path.write_bytes(data)
        try:
            probe = _run(
                ["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
                 "stream=codec_name,sample_rate,channels:format=duration", "-of", "json", str(path)],
                _PROBE_TIMEOUT,
            )
            decode = _run(["ffmpeg", "-v", "error", "-nostdin", "-stats", "-i", str(path), "-vn", "-f", "null", "-"], _DECODE_TIMEOUT)
        except FileNotFoundError as exc:  # dependency missing: not the student's fault
            raise AudioRejected("validator_unavailable", status.HTTP_503_SERVICE_UNAVAILABLE, "Chưa thể kiểm tra file âm thanh lúc này. Vui lòng thử lại sau.") from exc
        except subprocess.TimeoutExpired as exc:
            raise AudioRejected("validation_timeout", status.HTTP_422_UNPROCESSABLE_ENTITY, "Không đọc được file âm thanh (quá thời gian kiểm tra).") from exc

    try:
        info = json.loads(probe.stdout or b"{}")
    except ValueError:
        info = {}
    streams = info.get("streams") or []
    if probe.returncode != 0 or not streams:
        raise AudioRejected("no_audio_stream", status.HTTP_422_UNPROCESSABLE_ENTITY, "File không chứa luồng âm thanh hợp lệ.")
    # ffmpeg -stats prints progress on stderr; real decode errors are the lines that are not progress.
    err_lines = [ln for ln in decode.stderr.decode("utf-8", "replace").replace("\r", "\n").splitlines() if ln.strip() and "time=" not in ln and not ln.startswith("size=")]
    if decode.returncode != 0 or err_lines:
        raise AudioRejected("corrupt_audio", status.HTTP_422_UNPROCESSABLE_ENTITY, "File âm thanh bị lỗi hoặc không giải mã được.")

    stream = streams[0]
    duration: float | None
    try:
        duration = float((info.get("format") or {}).get("duration"))
    except (TypeError, ValueError):
        duration = None
    if duration is None or duration <= 0:
        # MediaRecorder WebM has no duration header: take the decoded length instead.
        times = _TIME.findall(decode.stderr.decode("utf-8", "replace"))
        duration = None
        if times:
            h, m, s = times[-1]
            duration = int(h) * 3600 + int(m) * 60 + float(s)
    if duration is None:
        raise AudioRejected("unknown_duration", status.HTTP_422_UNPROCESSABLE_ENTITY, "Không xác định được độ dài âm thanh.")
    if duration < settings.audio_min_duration_seconds:
        raise AudioRejected("too_short", status.HTTP_422_UNPROCESSABLE_ENTITY, "Bản ghi âm quá ngắn.")
    if duration > settings.audio_max_duration_seconds:
        raise AudioRejected("too_long", status.HTTP_422_UNPROCESSABLE_ENTITY, f"Bản ghi âm dài hơn giới hạn {int(settings.audio_max_duration_seconds)} giây.")
    try:
        rate = int(stream.get("sample_rate") or 0)
        channels = int(stream.get("channels") or 0)
    except (TypeError, ValueError):
        rate = channels = 0
    return AudioFacts(
        container=container,
        codec=str(stream.get("codec_name") or "unknown"),
        duration_s=round(duration, 3),
        sample_rate=rate,
        channels=channels,
        size_bytes=len(data),
    )


async def validate_audio_upload(
    data: bytes, *, extension: str, content_type: str | None = None, max_bytes: int | None = None
) -> AudioFacts:
    """Async entry point for route/service code: raises ``HTTPException`` with the standard status on refusal."""
    try:
        return await asyncio.to_thread(inspect_audio, data, extension=extension, content_type=content_type, max_bytes=max_bytes)
    except AudioRejected as exc:
        raise exc.to_http() from exc
