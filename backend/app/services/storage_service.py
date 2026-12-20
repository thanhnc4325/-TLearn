"""Local-filesystem file storage, behind a small interface so a future
S3-compatible backend is a new implementation, not a rewrite of callers."""

import uuid
from pathlib import Path

from app.core.config import get_settings

settings = get_settings()


class StorageService:
    def __init__(self, base_dir: str | None = None) -> None:
        self.base_dir = Path(base_dir or settings.upload_dir)
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def _resolve(self, relative_path: str) -> Path:
        return self.base_dir / relative_path

    def save_bytes(self, relative_dir: str, filename: str, data: bytes) -> str:
        target_dir = self._resolve(relative_dir)
        target_dir.mkdir(parents=True, exist_ok=True)
        path = target_dir / filename
        path.write_bytes(data)
        return str(Path(relative_dir) / filename)

    def read_bytes(self, relative_path: str) -> bytes:
        return self._resolve(relative_path).read_bytes()

    def exists(self, relative_path: str) -> bool:
        return self._resolve(relative_path).exists()

    def absolute_path(self, relative_path: str) -> Path:
        return self._resolve(relative_path)

    @staticmethod
    def unique_filename(original_name: str) -> str:
        suffix = Path(original_name).suffix
        return f"{uuid.uuid4()}{suffix}"


storage_service = StorageService()
