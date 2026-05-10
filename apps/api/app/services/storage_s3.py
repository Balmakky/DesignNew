"""S3-compatible object storage adapter.

Targets Cloudflare R2 by default but the same code works against AWS S3,
OCI Object Storage, MinIO, or any other S3-API-compatible bucket — just
point the env vars at a different endpoint.

The adapter implements the same ``ObjectStorage`` interface as the
local-disk adapter, so callers (ingestion service, viewer, file
download) don't change. The big difference: ``open_path()`` downloads
the object to a temp file before returning the path, since downstream
code expects a local Path it can read with PyMuPDF / Docling / etc.

Why download-to-temp instead of streaming? PyMuPDF and Docling both
need random access (seek) to a real file. Streaming via ``get_object``
would require reading the whole object into memory anyway — the temp
file is faster, bounded by disk, and lets us reuse the file across
multiple read calls within the same request (the OS caches it).

Temp files live in the current process's temp dir and are cleaned up
on process exit. For long-running workers we periodically GC older
temp files to keep disk bounded — see ``_gc_temp_cache`` below.
"""

from __future__ import annotations

import logging
import shutil
import tempfile
import threading
import time
from pathlib import Path
from uuid import uuid4

from fastapi import UploadFile

try:  # boto3 is only required when the cloud adapter is selected
    import boto3
    from botocore.client import Config as BotoConfig
except ImportError:  # pragma: no cover - allow local-dev without boto3
    boto3 = None  # type: ignore[assignment]
    BotoConfig = None  # type: ignore[assignment]

from app.core.config import settings
from app.services.storage import ObjectStorage

logger = logging.getLogger(__name__)


# Cache of remote-key → local-path so a worker that opens the same blob
# twice in one task doesn't pay the network cost twice. Bounded by
# periodic GC; entries older than the TTL get unlinked.
_TEMP_CACHE: dict[str, tuple[Path, float]] = {}
_TEMP_CACHE_LOCK = threading.Lock()
_TEMP_CACHE_TTL_SEC = 30 * 60  # 30 minutes — enough for the longest single ingestion


def _gc_temp_cache() -> None:
    now = time.time()
    expired: list[str] = []
    with _TEMP_CACHE_LOCK:
        for key, (path, fetched_at) in _TEMP_CACHE.items():
            if now - fetched_at > _TEMP_CACHE_TTL_SEC:
                expired.append(key)
        for key in expired:
            path, _ = _TEMP_CACHE.pop(key)
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass


class S3ObjectStorage(ObjectStorage):
    """S3-compatible storage backed by boto3.

    Configured entirely from ``settings.s3_*`` env vars. Same constructor
    works for R2, S3, OCI Object Storage, MinIO — only the endpoint URL,
    region, and addressing style differ.
    """

    def __init__(self) -> None:
        if boto3 is None:
            raise RuntimeError(
                "boto3 is not installed — install 'constructiq[api]' or set "
                "STORAGE_BACKEND=local for development."
            )
        if not settings.s3_bucket:
            raise RuntimeError("S3_BUCKET env var must be set when STORAGE_BACKEND=s3")
        self._bucket = settings.s3_bucket
        # ``signature_version=s3v4`` and explicit addressing style — R2
        # accepts both v2 and v4 but rejects mismatched ones; this combo
        # works for R2, AWS S3, OCI, and MinIO across the board.
        self._client = boto3.client(
            "s3",
            endpoint_url=settings.s3_endpoint_url or None,
            region_name=settings.s3_region or "auto",
            aws_access_key_id=settings.s3_access_key_id or None,
            aws_secret_access_key=settings.s3_secret_access_key or None,
            config=BotoConfig(
                signature_version="s3v4",
                s3={"addressing_style": settings.s3_addressing_style},
            ),
        )

    def save_upload(self, upload: UploadFile, prefix: str) -> tuple[str, int]:
        safe_name = Path(upload.filename or "upload.bin").name.replace(" ", "_")
        key = f"{prefix.strip('/')}/{uuid4()}-{safe_name}"
        upload.file.seek(0)
        # ``upload_fileobj`` streams via multipart for big files — we
        # don't have to load the whole PDF into memory. The default
        # part size (8MB) is fine for our typical 5–500MB design files.
        self._client.upload_fileobj(
            upload.file,
            self._bucket,
            key,
            ExtraArgs={
                "ContentType": upload.content_type or "application/octet-stream",
            },
        )
        # Read the resulting size by HEAD — we already streamed the
        # bytes so we don't have a counter handy.
        head = self._client.head_object(Bucket=self._bucket, Key=key)
        size = int(head.get("ContentLength", 0))
        return key, size

    def open_path(self, key: str) -> Path:
        """Return a local Path to the object's bytes.

        Downloads-to-temp on first call, returns the cached path on
        subsequent calls within the TTL window. Callers MUST NOT mutate
        the returned file; treat it as read-only.
        """
        # Reject path-traversal attempts — keys are server-controlled
        # but defense-in-depth doesn't cost anything.
        if ".." in key or key.startswith("/"):
            raise ValueError(f"invalid storage key: {key!r}")

        with _TEMP_CACHE_LOCK:
            cached = _TEMP_CACHE.get(key)
        if cached is not None:
            path, fetched_at = cached
            if path.exists() and (time.time() - fetched_at) <= _TEMP_CACHE_TTL_SEC:
                return path
            # Stale or missing — drop and re-fetch
            with _TEMP_CACHE_LOCK:
                _TEMP_CACHE.pop(key, None)
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass

        # Periodically clear out old temp files so a long-running worker
        # doesn't fill the disk.
        if len(_TEMP_CACHE) > 64:
            _gc_temp_cache()

        # Download to temp. NamedTemporaryFile with delete=False so we
        # can close the handle and return the path.
        suffix = Path(key).suffix
        fd = tempfile.NamedTemporaryFile(prefix="wh-", suffix=suffix, delete=False)
        try:
            self._client.download_fileobj(self._bucket, key, fd)
        finally:
            fd.close()
        path = Path(fd.name)

        with _TEMP_CACHE_LOCK:
            _TEMP_CACHE[key] = (path, time.time())
        return path

    def delete(self, key: str) -> bool:
        """Idempotent delete. Returns False if the object didn't exist."""
        try:
            self._client.head_object(Bucket=self._bucket, Key=key)
        except Exception:
            return False
        try:
            self._client.delete_object(Bucket=self._bucket, Key=key)
        except Exception:
            logger.exception("Failed to delete S3 object %s/%s", self._bucket, key)
            return False
        # Also drop any cached temp file
        with _TEMP_CACHE_LOCK:
            entry = _TEMP_CACHE.pop(key, None)
        if entry is not None:
            try:
                entry[0].unlink(missing_ok=True)
            except OSError:
                pass
        return True
