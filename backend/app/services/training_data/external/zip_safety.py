"""Safe extraction of an uploaded dataset ZIP (External Dataset Import).

Refuses: path traversal ("zip-slip"), absolute paths, drive letters, backslash tricks, symlink
entries, duplicate/case-colliding names, nested archives, disallowed extensions, too many files,
oversized members/archives, and implausible compression ratios (zip bombs). Bytes are counted as
they are WRITTEN, so a lying central directory cannot smuggle more data than the limits allow.
"""

import os
import stat
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

ALLOWED_EXTENSIONS = frozenset({".wav", ".flac", ".mp3", ".csv", ".json", ".jsonl", ".txt"})
NESTED_ARCHIVES = frozenset({".zip", ".gz", ".tgz", ".tar", ".7z", ".rar", ".bz2", ".xz"})


class UnsafeArchiveError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ZipLimits:
    max_files: int = 5000
    max_total_bytes: int = 1 * 1024**3
    max_member_bytes: int = 200 * 1024**2
    max_ratio: float = 200.0  # uncompressed / compressed, only enforced for members > 1 MiB
    allowed_extensions: frozenset[str] = ALLOWED_EXTENSIONS


def _clean_member_name(name: str) -> str:
    if "\\" in name or "\x00" in name:
        raise UnsafeArchiveError("bad_name", f"illegal characters in member name: {name!r}")
    p = PurePosixPath(name)
    if p.is_absolute() or (len(name) > 1 and name[1] == ":"):
        raise UnsafeArchiveError("absolute_path", f"absolute path in archive: {name!r}")
    if any(part in ("..", "") for part in p.parts):
        raise UnsafeArchiveError("path_traversal", f"path traversal in archive: {name!r}")
    return str(p)


def extract_zip(zip_path: Path, dest_dir: Path, limits: ZipLimits | None = None) -> list[str]:
    """Extracts into `dest_dir` (created) and returns the sorted relative POSIX paths written."""
    limits = limits or ZipLimits()
    dest_dir = Path(dest_dir)
    dest_root = dest_dir.resolve()
    try:
        zf = zipfile.ZipFile(zip_path)
    except zipfile.BadZipFile as exc:
        raise UnsafeArchiveError("bad_zip", "not a valid ZIP archive") from exc
    with zf:
        infos = [i for i in zf.infolist() if not i.is_dir()]
        if len(infos) > limits.max_files:
            raise UnsafeArchiveError("too_many_files", f"{len(infos)} files > limit {limits.max_files}")
        if sum(i.file_size for i in infos) > limits.max_total_bytes:
            raise UnsafeArchiveError("too_large", "declared uncompressed size exceeds the limit")

        seen: set[str] = set()
        plan: list[tuple[zipfile.ZipInfo, str]] = []
        for info in infos:
            mode = info.external_attr >> 16
            if stat.S_ISLNK(mode):
                raise UnsafeArchiveError("symlink", f"symlink entry refused: {info.filename!r}")
            if info.flag_bits & 0x1:
                raise UnsafeArchiveError("encrypted", f"encrypted member refused: {info.filename!r}")
            rel = _clean_member_name(info.filename)
            ext = PurePosixPath(rel).suffix.lower()
            if ext in NESTED_ARCHIVES:
                raise UnsafeArchiveError("nested_archive", f"nested archive refused: {rel!r}")
            if ext not in limits.allowed_extensions:
                raise UnsafeArchiveError("disallowed_extension", f"extension {ext or '(none)'} not allowed: {rel!r}")
            key = rel.lower()
            if key in seen:
                raise UnsafeArchiveError("duplicate_name", f"duplicate (case-insensitive) member: {rel!r}")
            seen.add(key)
            if info.file_size > limits.max_member_bytes:
                raise UnsafeArchiveError("member_too_large", f"member too large: {rel!r}")
            if info.file_size > 1024**2 and info.compress_size > 0 and info.file_size / info.compress_size > limits.max_ratio:
                raise UnsafeArchiveError("compression_ratio", f"suspicious compression ratio: {rel!r}")
            plan.append((info, rel))

        dest_dir.mkdir(parents=True, exist_ok=True)
        total = 0
        written: list[str] = []
        for info, rel in plan:
            target = (dest_root / rel).resolve()
            if dest_root != target and dest_root not in target.parents:
                raise UnsafeArchiveError("path_traversal", f"resolved outside destination: {rel!r}")
            target.parent.mkdir(parents=True, exist_ok=True)
            n = 0
            with zf.open(info) as src, open(target, "xb") as out:
                while chunk := src.read(64 * 1024):
                    n += len(chunk)
                    total += len(chunk)
                    if n > limits.max_member_bytes or total > limits.max_total_bytes:
                        out.close()
                        os.unlink(target)
                        raise UnsafeArchiveError("too_large", "actual extracted size exceeds the limit")
                    out.write(chunk)
            written.append(rel)
        return sorted(written)
