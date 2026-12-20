"""Where training audio lives and how it is read/written safely.

Two roots, selected by the `audio_ref` prefix stored on a sample (references never contain absolute
paths and can never escape their root):
  "uploads:<path>"  -> <upload_dir>/<path>          (a student's existing speaking recording)
  "<path>"          -> <upload_dir>/training/<path> (external import audio, teacher recordings)
"""

import os
from collections.abc import Awaitable, Callable
from pathlib import Path

from app.core.config import get_settings
from app.services.training_data.domain import DomainError

UPLOADS_PREFIX = "uploads:"
CHUNK = 1024 * 1024
MEDIA_TYPES = {".wav": "audio/wav", ".flac": "audio/flac", ".mp3": "audio/mpeg", ".webm": "audio/webm", ".ogg": "audio/ogg"}


def uploads_root() -> Path:
    return Path(get_settings().upload_dir)


def training_root() -> Path:
    return uploads_root() / "training"


def resolve_audio_path(audio_ref: str) -> Path:
    if not audio_ref or "\x00" in audio_ref:
        raise DomainError("not_found", "audio not available")
    if audio_ref.startswith(UPLOADS_PREFIX):
        root, rel = uploads_root(), audio_ref[len(UPLOADS_PREFIX):]
    else:
        root, rel = training_root(), audio_ref
    root = root.resolve()
    path = (root / rel).resolve()
    if path != root and root not in path.parents:
        raise DomainError("not_found", "audio not available")
    if not path.is_file():
        raise DomainError("not_found", "audio not available")
    return path


def media_type_for(path: Path) -> str:
    return MEDIA_TYPES.get(path.suffix.lower(), "application/octet-stream")


async def write_limited(read: Callable[[int], Awaitable[bytes]], dest: Path, max_bytes: int) -> int:
    """Stream an upload to `dest` counting bytes as they arrive; refuses (and deletes the partial
    file) as soon as `max_bytes` is exceeded, so an oversized upload is never held in memory/disk."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    total = 0
    out = open(dest, "xb")  # FileExistsError propagates untouched: an existing file is never deleted
    try:
        with out:
            while chunk := await read(CHUNK):
                total += len(chunk)
                if total > max_bytes:
                    raise DomainError("too_large", f"upload exceeds the {max_bytes // (1024 * 1024)} MB limit")
                out.write(chunk)
    except BaseException:
        try:
            os.unlink(dest)  # only the partial file THIS call created
        except FileNotFoundError:
            pass
        raise
    if total == 0:
        os.unlink(dest)
        raise DomainError("empty_upload", "the uploaded file is empty")
    return total
