import logging
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select

from app.db.session import SessionLocal
from app.models import (
    KbDocument,
    KbDocumentVersion,
    KbFolder,
    ProcessingStatus,
    ProcessingTask,
    ReviewRun,
    Submission,
    SubmissionFile,
    SubmissionStatus,
)
from app.services.document_service import get_document_service
from app.services.ingestion import RegulationIngestionService
from app.services.llm import (
    get_ingestion_llm_provider,
    resolve_ingestion_model,
)
from app.services.retrieval import get_retriever
from app.services.review_engine import ReviewEngine
from app.services.storage import get_storage

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("constructiq.worker")

# Tasks that have been "running" for longer than this WITHOUT updating
# their row are presumed dead. Healthy long-running tasks heartbeat via
# ``_mark()`` (every progress bump commits the task row, refreshing
# ``updated_at``). Vision-extracting a single page commits inside the
# pipeline, so a real ingestion bumps progress every 5–30 seconds.
#
# Default raised from 8 → 30 min once vision-grounded synthesis with
# tool-use loops + self-critique landed: a single review can run
# 14 findings × 4 vision-tool calls × 1 self-critique = ~70 LLM
# round-trips, taking 20-25 min wall-clock. The previous 8-min cap
# falsely zombie'd those reviews mid-flight, the watchdog reset the
# task to "queued", and the next worker started it over from scratch
# — infinite re-reclaim loop. The review engine also heartbeats per
# cluster now (review_engine.py), but the threshold change is the
# safety net for any path that doesn't yet.
#
# 5-min per-LLM-call hard cap (services/llm.py: _LLM_HTTP_TIMEOUT)
# still protects against a single hung call.
ZOMBIE_TASK_AFTER_MIN = int(os.getenv("ZOMBIE_TASK_AFTER_MIN", "30"))

# A worker only claims tasks with priority >= this floor. Default 0 =
# claim anything (mixed-mode worker). Set to 5 on a dedicated
# "foreground" worker so it's reserved for review_execution (10) and
# submission_file_extract (5), guaranteeing one always-available slot
# even when KB ingestion (priority 0) saturates the rest of the pool.
WORKER_MIN_PRIORITY = int(os.getenv("WORKER_MIN_PRIORITY", "0"))


def process_once() -> int:
    processed = 0
    with SessionLocal() as db:
        # Stuck-task recovery — anything in "running" beyond the
        # zombie window gets reset to "queued" so it gets re-picked up.
        # Without this, laptop-sleep / Docker Desktop suspend leaves
        # tasks hanging forever and the queue silently stalls.
        cutoff = datetime.now(timezone.utc) - timedelta(minutes=ZOMBIE_TASK_AFTER_MIN)
        zombies = db.scalars(
            select(ProcessingTask).where(
                ProcessingTask.status == ProcessingStatus.running,
                ProcessingTask.updated_at < cutoff,
            )
        ).all()
        for z in zombies:
            logger.warning(
                "Reclaiming zombie task %s (last update %s); resetting to queued",
                z.id, z.updated_at,
            )
            z.status = ProcessingStatus.queued
            z.error_message = (
                f"Reclaimed: previous worker stopped without completing "
                f"(last update {z.updated_at.isoformat()})"
            )
        if zombies:
            db.commit()

        # Orphan-version recovery — KbDocumentVersion rows that are
        # "queued" but have no corresponding ProcessingTask. This
        # happens when a synchronous bulk-ingest endpoint died mid-loop
        # in the past (the request thread timed out before queueing
        # the task), or when a task row was deleted while its version
        # was still pending. Without this sweep those versions sit in
        # "queued" forever and the user sees "I uploaded 10 but only 3
        # got processed". Cheap query, only emits a task if the version
        # is genuinely orphaned.
        orphan_versions = db.scalars(
            select(KbDocumentVersion).where(
                KbDocumentVersion.status == ProcessingStatus.queued,
                ~KbDocumentVersion.id.in_(
                    select(ProcessingTask.target_id).where(
                        ProcessingTask.target_type == "kb_document_version",
                        ProcessingTask.status.in_(
                            (
                                ProcessingStatus.queued,
                                ProcessingStatus.running,
                            )
                        ),
                    )
                ),
            ).limit(50)
        ).all()
        for ov in orphan_versions:
            # Pull org id from the parent folder so the task is scoped
            # correctly. If the document or folder is gone, the version
            # is dead — mark it failed and move on.
            doc = db.get(KbDocument, ov.document_id)
            if doc is None:
                ov.status = ProcessingStatus.failed
                continue
            folder = db.get(KbFolder, doc.folder_id)
            org_id = getattr(folder, "organization_id", None) if folder else None
            if not org_id:
                ov.status = ProcessingStatus.failed
                continue
            logger.warning(
                "Recovering orphan KB version %s (document %s) — no task; queueing fresh ingest",
                ov.id, ov.document_id,
            )
            db.add(
                ProcessingTask(
                    organization_id=org_id,
                    task_type="regulation_ingestion",
                    target_type="kb_document_version",
                    target_id=ov.id,
                    status=ProcessingStatus.queued,
                    progress=0,
                    payload={
                        "document_id": ov.document_id,
                        "trigger": "orphan_recovery",
                    },
                )
            )
        if orphan_versions:
            db.commit()

        # Claim a batch of queued tasks atomically. ``with_for_update(
        # skip_locked=True)`` makes this safe to run with multiple
        # worker containers — concurrent workers see different rows
        # rather than fighting over the same one. Falls back to a plain
        # SELECT on SQLite (which doesn't support row-level locks),
        # which is fine because tests run a single worker anyway.
        bind = db.get_bind()
        is_postgres = bind is not None and bind.dialect.name == "postgresql"
        # Priority lane — review_execution tasks (priority=10) and
        # submission_file_extract (priority=5) jump ahead of regulation
        # ingestion (priority=0). Foreground workers (WORKER_MIN_PRIORITY
        # > 0) skip low-priority tasks entirely so they're reserved as
        # a fast lane for user-initiated work. Within a priority band
        # the order is still FIFO by created_at.
        query = (
            select(ProcessingTask)
            .where(
                ProcessingTask.status == ProcessingStatus.queued,
                ProcessingTask.priority >= WORKER_MIN_PRIORITY,
            )
            .order_by(
                ProcessingTask.priority.desc(),
                ProcessingTask.created_at.asc(),
            )
            .limit(5)
        )
        if is_postgres:
            query = query.with_for_update(skip_locked=True)
        tasks = db.scalars(query).all()
        for task in tasks:
            # Mark the task running up-front so the UI can tell the worker
            # picked it up (vs. still sitting in the queue). ``ReviewEngine``
            # separately moves ``review_run.status`` to ``running``.
            task.status = ProcessingStatus.running
            db.commit()

            try:
                if task.task_type == "regulation_ingestion" and task.target_type == "kb_document_version":
                    # Resolve the org's picked ingestion model from
                    # app_settings — same path the API takes when
                    # uploads are first queued. Without this, a worker
                    # restart (or the zombie-reclaim path) would
                    # silently fall back to the env-default model
                    # (Haiku) even though the admin selected Sonnet
                    # in the Settings UI. Logged below so the model
                    # actually firing is visible per-task.
                    ingestion_llm = None
                    try:
                        if task.organization_id:
                            model_id, is_override = resolve_ingestion_model(
                                db, task.organization_id
                            )
                            ingestion_llm = get_ingestion_llm_provider(
                                model_override=model_id
                            )
                            logger.info(
                                "Ingestion task %s using model=%s (override=%s)",
                                task.id, model_id, is_override,
                            )
                    except Exception:
                        logger.exception(
                            "Failed to resolve ingestion model for org %s; "
                            "falling back to env default.",
                            task.organization_id,
                        )
                    RegulationIngestionService(
                        get_storage(),
                        get_document_service(),
                        llm=ingestion_llm,
                    ).ingest_version(
                        db, task.target_id, task.id
                    )
                    processed += 1
                elif task.task_type == "submission_file_extract" and task.target_type == "submission_file":
                    # Async submission-file pipeline. The api endpoint
                    # is now thin (save + queue + return) so PyMuPDF
                    # segfaults that used to take down the entire api
                    # process now only kill the worker (which auto-
                    # restarts and the next worker picks up unaffected
                    # tasks). This handler does THREE things in order:
                    #
                    #   1. extract_text_fast — PyMuPDF / Docling text
                    #      pull, populates extracted_text + page_count.
                    #   2. sheet_index — for design PDFs, parse the
                    #      sheet number list out of the extracted text.
                    #   3. classify — vision-first per-file
                    #      classifier, populates document_kind /
                    #      discipline / document_role + title-block
                    #      fields. Vision call is bounded per-file so
                    #      a big package doesn't hammer Anthropic.
                    #
                    # Each step is independently fault-tolerant: a
                    # failure in classification still ships the
                    # extracted text, so the file is at least usable
                    # in retrieval / viewer.
                    sf = db.get(SubmissionFile, task.target_id)
                    if sf is None:
                        task.status = ProcessingStatus.failed
                        task.error_message = "Submission file vanished before extraction"
                        db.commit()
                        continue

                    # Helper to strip PostgreSQL-incompatible NUL bytes
                    # from text the extractor might return. Same logic
                    # as the upload endpoint's _strip_postgres_nuls.
                    def _scrub_nuls(value: Any) -> Any:
                        if isinstance(value, str):
                            return value.replace("\x00", "")
                        if isinstance(value, dict):
                            return {k: _scrub_nuls(v) for k, v in value.items()}
                        if isinstance(value, list):
                            return [_scrub_nuls(v) for v in value]
                        return value

                    extracted = None
                    extraction_failed_reason: str | None = None

                    # ── Step 1: extract text ───────────────────────
                    try:
                        docs = get_document_service()
                        path = get_storage().open_path(sf.storage_key)
                        extracted = docs.extract_text_fast(
                            path, sf.content_type or "application/octet-stream"
                        )
                        sf.page_count = extracted.page_count
                        sf.extracted_text = _scrub_nuls(
                            (extracted.full_text or "")
                        )[:300_000]
                    except Exception as exc:
                        logger.exception(
                            "Submission-file extraction failed: %s", sf.id,
                        )
                        extraction_failed_reason = str(exc)[:500]

                    # ── Step 2: sheet index (design PDFs only) ──────
                    sheet_index: list[dict[str, Any]] = []
                    if (
                        extracted is not None
                        and getattr(sf.role, "value", str(sf.role)) == "design"
                        and "pdf" in (sf.content_type or "").lower()
                    ):
                        try:
                            from app.services.sheet_index_extractor import extract_sheet_index
                            sheet_index = extract_sheet_index(extracted)
                        except Exception:
                            logger.exception(
                                "Sheet-index extraction failed for %s", sf.filename,
                            )

                    # ── Step 3: classify ────────────────────────────
                    classification = None
                    if extraction_failed_reason is None:
                        try:
                            from app.services.submission_classifier import (
                                classify_submission_file,
                            )
                            from app.models import FileRole as _FileRole
                            role_val = getattr(sf.role, "value", str(sf.role))
                            classification = classify_submission_file(
                                filename=sf.filename or "upload.bin",
                                extracted_text=sf.extracted_text,
                                storage_path=get_storage().open_path(sf.storage_key),
                                enable_vision_fallback=(
                                    role_val in (_FileRole.design.value, _FileRole.context.value)
                                    and "pdf" in (sf.content_type or "").lower()
                                ),
                            )
                        except Exception:
                            logger.exception(
                                "Per-file classification failed for %s", sf.filename,
                            )

                    # ── Persist combined results ───────────────────
                    existing_meta = dict(sf.metadata_json or {})
                    if extracted is not None and extracted.metadata:
                        existing_meta.update(extracted.metadata or {})
                    if sheet_index:
                        existing_meta["sheet_index"] = sheet_index
                    if classification is not None:
                        existing_meta["classification"] = classification.to_metadata()
                        sf.document_kind = classification.document_kind
                        sf.discipline = classification.discipline
                        sf.document_role = classification.document_role
                    if extraction_failed_reason is not None:
                        existing_meta["extraction_status"] = "failed"
                        existing_meta["extraction_error"] = extraction_failed_reason
                        task.status = ProcessingStatus.failed
                        task.error_message = extraction_failed_reason
                    else:
                        existing_meta["extraction_status"] = "completed"
                        task.status = ProcessingStatus.completed
                        task.progress = 100
                    sf.metadata_json = _scrub_nuls(existing_meta)
                    db.commit()
                    processed += 1
                elif task.task_type == "review_execution" and task.target_type == "review_run":
                    run = db.get(ReviewRun, task.target_id)
                    if run is None:
                        task.status = ProcessingStatus.failed
                        task.error_message = "Review run vanished before it could start"
                        db.commit()
                        continue
                    try:
                        # Pass the task so the engine can heartbeat between
                        # findings — without this the synthesis loop runs
                        # 20+ min without touching the task row and the
                        # zombie watchdog falsely reclaims it mid-flight.
                        ReviewEngine(get_retriever()).run(db, run, task=task)
                    except Exception as exc:  # pragma: no cover - operational guard
                        logger.exception("Review run failed: %s", run.id)
                        # Make the failure observable from the reviewer UI:
                        # the run carries the error_message, and the
                        # submission flips back out of ``in_review`` so
                        # the user isn't stuck on a perpetual "In Review".
                        run.status = ProcessingStatus.failed
                        run.stage = "failed"
                        run.error_message = str(exc)[:2000]
                        submission = db.get(Submission, run.submission_id)
                        if (
                            submission is not None
                            and submission.status == SubmissionStatus.in_review
                        ):
                            submission.status = SubmissionStatus.received
                        task.status = ProcessingStatus.failed
                        task.error_message = str(exc)[:2000]
                        db.commit()
                        continue
                    task.status = ProcessingStatus.completed
                    task.progress = 100
                    db.commit()
                    processed += 1
                else:
                    task.status = ProcessingStatus.failed
                    task.error_message = f"Unsupported task: {task.task_type}/{task.target_type}"
                    db.commit()
            except Exception as exc:  # pragma: no cover - operational guard
                logger.exception("Task failed: %s", task.id)
                task.status = ProcessingStatus.failed
                task.error_message = str(exc)[:2000]
                db.commit()
    return processed


def main() -> None:
    mode = (
        "foreground-only (priority >= %d)" % WORKER_MIN_PRIORITY
        if WORKER_MIN_PRIORITY > 0
        else "mixed-mode (all priorities)"
    )
    logger.info("Worker started — %s", mode)
    while True:
        count = process_once()
        if count == 0:
            time.sleep(2)


if __name__ == "__main__":
    main()

