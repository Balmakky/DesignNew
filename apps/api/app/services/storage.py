import shutil
from pathlib import Path
from uuid import uuid4

from fastapi import UploadFile

from app.core.config import settings


class ObjectStorage:
    def save_upload(self, upload: UploadFile, prefix: str) -> tuple[str, int]:
        raise NotImplementedError

    def open_path(self, key: str) -> Path:
        raise NotImplementedError

    def delete(self, key: str) -> bool:
        raise NotImplementedError


class LocalObjectStorage(ObjectStorage):
    def __init__(self, root: Path | None = None) -> None:
        self.root = (root or settings.object_storage_root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def save_upload(self, upload: UploadFile, prefix: str) -> tuple[str, int]:
        safe_name = Path(upload.filename or "upload.bin").name.replace(" ", "_")
        key = f"{prefix.strip('/')}/{uuid4()}-{safe_name}"
        target = self.root / key
        target.parent.mkdir(parents=True, exist_ok=True)
        upload.file.seek(0)
        with target.open("wb") as fh:
            shutil.copyfileobj(upload.file, fh)
        return key, target.stat().st_size

    def open_path(self, key: str) -> Path:
        path = (self.root / key).resolve()
        if not str(path).startswith(str(self.root)):
            raise ValueError("storage key escapes storage root")
        return path

    def delete(self, key: str) -> bool:
        """Remove the file backing a storage key. Idempotent — returns False
        if the file doesn't exist (already deleted, or never persisted).

        Used by recursive folder deletion to clean up uploaded PDFs without
        leaving orphan blobs filling /data/storage. We deliberately don't
        prune empty parent dirs here — they'd race with concurrent uploads.
        """
        try:
            path = self.open_path(key)
        except ValueError:
            return False
        if not path.exists():
            return False
        path.unlink()
        return True


def get_storage() -> ObjectStorage:
    """Pick a storage backend based on STORAGE_BACKEND env var.

    "local" (default) → LocalObjectStorage on a mounted volume.
    "s3"              → S3ObjectStorage. Targets any S3-compatible
                        bucket (Cloudflare R2, AWS S3, OCI, MinIO).

    The decision happens at call time, not import time, so flipping
    the env var doesn't require restarting the import graph (matters
    for tests + local dev where you may bounce between modes).
    """
    backend = (settings.storage_backend or "local").lower()
    if backend == "s3":
        from app.services.storage_s3 import S3ObjectStorage  # local import — boto3 only required when used

        return S3ObjectStorage()
    return LocalObjectStorage()

