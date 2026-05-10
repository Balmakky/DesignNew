"""Backfill per-file classification for submission_files uploaded
before the May 2026 vision-first classifier shipped.

Why: the migration (0013) adds the columns but leaves them NULL on
existing rows. Until those NULLs are populated, the inventory builder
and the future find_sheets tool fall back to legacy filename-only
behaviour for those files — they still work, they just don't benefit
from the new routing.

This script walks every submission_files row whose ``document_kind``
is NULL and runs the classifier exactly the way an upload would. Uses
the stored ``extracted_text`` for the text-content layer and renders
page 1 from storage for the vision layer (when enabled).

Usage from inside the api container::

    docker compose exec api python -m app.scripts.backfill_submission_classifications

Optional flags::

    --submission-id <uuid>   only process files in one submission
    --no-vision              skip the vision call (text + AIA prefix only,
                             cheaper but less accurate on raw drawings)
    --batch-size 20          commit every N files (default 20)
    --dry-run                print what would happen without writing
    --force                  re-classify even rows whose document_kind
                             is already set

Cost: ~$0.003 per file with vision on. A 100-file backfill ≈ $0.30.
"""

from __future__ import annotations

import argparse
import logging
import sys
import time

from sqlalchemy import select

from app.db.session import SessionLocal
from app.models import SubmissionFile
from app.services.storage import get_storage

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)
logger = logging.getLogger("backfill_classifications")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        description="Backfill submission_file classifications."
    )
    parser.add_argument("--submission-id", help="Only process this submission's files.")
    parser.add_argument("--no-vision", action="store_true", help="Skip vision; use text + AIA prefix only.")
    parser.add_argument("--batch-size", type=int, default=20)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-classify even rows that already have document_kind set.",
    )
    args = parser.parse_args(argv)

    from app.services.submission_classifier import classify_submission_file

    storage = get_storage()
    processed = 0
    skipped = 0
    errors = 0

    with SessionLocal() as db:
        q = select(SubmissionFile)
        if args.submission_id:
            q = q.where(SubmissionFile.submission_id == args.submission_id)
        if not args.force:
            q = q.where(SubmissionFile.document_kind.is_(None))

        files = list(db.scalars(q))
        total = len(files)
        logger.info("Found %d submission_files to process", total)

        if total == 0:
            logger.info("Nothing to do.")
            return 0

        t0 = time.time()
        for i, sf in enumerate(files, 1):
            try:
                # Resolve the storage path. Skip silently when the
                # underlying file no longer exists (e.g. the storage
                # was wiped between deployments).
                try:
                    storage_path = storage.open_path(sf.storage_key)
                    if not storage_path.exists():
                        logger.warning(
                            "[%d/%d] %s: storage file missing; skipping",
                            i, total, sf.filename,
                        )
                        skipped += 1
                        continue
                except Exception:
                    logger.exception(
                        "[%d/%d] %s: cannot resolve storage path; skipping",
                        i, total, sf.filename,
                    )
                    skipped += 1
                    continue

                enable_vision = (
                    not args.no_vision
                    and "pdf" in (sf.content_type or "").lower()
                )

                cls = classify_submission_file(
                    filename=sf.filename,
                    extracted_text=sf.extracted_text,
                    storage_path=storage_path,
                    enable_vision_fallback=enable_vision,
                )

                logger.info(
                    "[%d/%d] %s -> kind=%s disc=%s role=%s sheet=%s",
                    i, total, sf.filename[:50],
                    cls.document_kind, cls.discipline, cls.document_role,
                    cls.sheet_number or "-",
                )

                if args.dry_run:
                    continue

                sf.document_kind = cls.document_kind
                sf.discipline = cls.discipline
                sf.document_role = cls.document_role
                # Merge classification metadata into the existing
                # metadata_json blob (don't clobber other keys).
                meta = dict(sf.metadata_json or {})
                meta["classification"] = cls.to_metadata()
                sf.metadata_json = meta
                processed += 1

                # Periodic commit so a crash 200 files in doesn't lose
                # everything that was already done.
                if processed % args.batch_size == 0:
                    db.commit()
                    logger.info(
                        "  committed batch (%d/%d, elapsed %.1fs)",
                        processed, total, time.time() - t0,
                    )
            except Exception:
                logger.exception("[%d/%d] %s: classification failed", i, total, sf.filename)
                errors += 1
                continue

        if not args.dry_run:
            db.commit()

    elapsed = time.time() - t0
    logger.info(
        "Done. processed=%d skipped=%d errors=%d total=%d in %.1fs",
        processed, skipped, errors, total, elapsed,
    )
    return 0 if errors == 0 else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
