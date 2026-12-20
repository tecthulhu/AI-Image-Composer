"""Job worker: claims jobs from the queue and runs them.

Queue semantics live in job_queue.py; per-job-type rendering in handlers/ (no image
backend needed) and adapters/ (image generation); image math in imaging.py.
"""

import argparse
import logging
import os
import signal
import threading
from enum import StrEnum

from apps.api.db import models as db_models
from apps.api.db.session import get_session_local
from apps.api.services.artifact_store import LocalArtifactStore
from apps.worker.handlers.composite import render_final_composite
from apps.worker.handlers.refine import render_refinement_pass
from apps.worker.handlers.zones import render_zone_composite
from apps.worker.job_queue import (
    LeaseKeeper,
    QueueSettings,
    RetryableJobError,
    claim_next_job,
    complete_job,
    default_worker_id,
    fail_job,
    reap_expired_leases,
)
from apps.worker.jobdata import append_job_log, to_int
from apps.worker.model_adapters import resolve_adapter
from sqlalchemy.orm import Session


def _configure_worker_logger() -> logging.Logger:
    level_name = os.getenv("AIIC_LOG_LEVEL", "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)
    root_logger = logging.getLogger()
    if not root_logger.handlers:
        logging.basicConfig(
            level=level,
            format="%(asctime)s level=%(levelname)s service=worker event=%(message)s",
        )
    logger = logging.getLogger("aiic.worker")
    logger.setLevel(level)
    return logger


worker_logger = _configure_worker_logger()


WORKER_ID = default_worker_id()


_artifact_store: LocalArtifactStore | None = None


def get_artifact_store() -> LocalArtifactStore:
    global _artifact_store
    if _artifact_store is None:
        _artifact_store = LocalArtifactStore.from_env()
    return _artifact_store


def run_once() -> None:
    worker_logger.info("worker_heartbeat status=ok")


def _persist_artifact(
    db: Session,
    job: db_models.Job,
    png_bytes: bytes,
    subtype: str,
    width: int,
    height: int,
    metadata_json: dict[str, object],
) -> str:
    artifact_store = get_artifact_store()
    artifact_record = artifact_store.create(
        data=png_bytes,
        filename=f"{job.id}.png",
        content_type="image/png",
        scene_id=job.scene_id,
        artifact_type="IMAGE",
        subtype=subtype,
    )

    artifact = db_models.Artifact(
        id=artifact_record.id,
        scene_id=job.scene_id,
        type="IMAGE",
        subtype=subtype,
        uri=artifact_record.uri,
        width=width,
        height=height,
        format="png",
        metadata_json=metadata_json,
    )
    db.add(artifact)
    return artifact.id


def _load_artifact_bytes(artifact_id: str) -> bytes | None:
    """Artifact payload for renderers (e.g. a selected wireframe), checksum-verified."""
    try:
        stored = get_artifact_store().get(artifact_id)
    except Exception as exc:
        worker_logger.warning(
            "worker_artifact_load_failed artifact_id=%s error=%s", artifact_id, exc
        )
        return None
    return None if stored is None else stored.file_path.read_bytes()


def _render_model_adapter_job(
    job: db_models.Job,
) -> tuple[bytes, int, int, str, dict[str, object], bytes | None, str | None]:
    adapter = resolve_adapter(job.job_type)
    result = adapter.render(
        scene_id=job.scene_id,
        job_id=job.id,
        input_payload=job.input_json or {},
        load_artifact=_load_artifact_bytes,
    )
    metadata = {
        **result.metadata,
        "adapter": result.adapter_name,
        "job_id": job.id,
    }
    return (
        result.png_bytes,
        result.width,
        result.height,
        result.subtype,
        metadata,
        result.mask_png_bytes,
        result.mask_subtype,
    )


def _execute_job(db: Session, job: db_models.Job, written_artifact_ids: list[str]) -> list[str]:
    """Render a claimed job and stage its artifacts in ``db``. Returns output artifact ids.

    Every artifact file written is recorded in ``written_artifact_ids`` as soon as it
    exists, so the caller can delete the files if the attempt does not commit.
    """

    def persist(**kwargs: object) -> str:
        artifact_id = _persist_artifact(db=db, job=job, **kwargs)  # type: ignore[arg-type]
        written_artifact_ids.append(artifact_id)
        return artifact_id

    append_job_log(job, f"Processing job {job.id} ({job.job_type})")
    store = get_artifact_store()

    mask_png: bytes | None = None
    mask_subtype: str | None = None
    extra_artifact_ids: list[str] = []

    if job.job_type == "FINAL_COMPOSITE":
        composite_png, width, height, composed_objects = render_final_composite(
            db=db, job=job, store=get_artifact_store()
        )
        subtype = "COMPOSITE"
        metadata_json: dict[str, object] = {
            "adapter": "simple_alpha_v1",
            "job_id": job.id,
            "composed_object_count": composed_objects,
        }
        append_job_log(job, f"Composited {composed_objects} object artifact(s)")
        append_job_log(job, "Final composite rendered via simple alpha pass")
    elif job.job_type == "ZONE_RENDER":
        (
            composite_png,
            width,
            height,
            metadata_json,
            zone_artifacts,
        ) = render_zone_composite(db=db, job=job, store=store)
        subtype = "COMPOSITE"
        for zone_artifact in zone_artifacts:
            zone_artifact_id = persist(
                png_bytes=zone_artifact["png_bytes"],
                subtype=str(zone_artifact["subtype"]),
                width=to_int(zone_artifact["width"], 1),
                height=to_int(zone_artifact["height"], 1),
                metadata_json=zone_artifact["metadata"]
                if isinstance(zone_artifact["metadata"], dict)
                else {},
            )
            extra_artifact_ids.append(zone_artifact_id)
        append_job_log(job, f"Generated {len(extra_artifact_ids)} zone artifact(s)")
        append_job_log(job, "Zone render pipeline stitched zones into composite")
    elif job.job_type == "REFINE":
        composite_png, width, height, metadata_json = render_refinement_pass(
            db=db, job=job, store=get_artifact_store()
        )
        subtype = "REFINED"
        append_job_log(
            job,
            "Refinement pass applied at strength "
            f"{metadata_json.get('refine_strength')} "
            f"(palette={metadata_json.get('palette_preset')}, "
            f"lighting={metadata_json.get('lighting_profile')}, "
            f"harmonization={metadata_json.get('harmonization_strength')})",
        )
    else:
        (
            composite_png,
            width,
            height,
            subtype,
            metadata_json,
            mask_png,
            mask_subtype,
        ) = _render_model_adapter_job(job)
        append_job_log(job, f"Rendered via adapter {metadata_json['adapter']}")

    artifact_id = persist(
        png_bytes=composite_png,
        subtype=subtype,
        width=width,
        height=height,
        metadata_json=metadata_json,
    )
    output_artifact_ids = [artifact_id, *extra_artifact_ids]
    if mask_png and mask_subtype:
        mask_artifact_id = persist(
            png_bytes=mask_png,
            subtype=mask_subtype,
            width=width,
            height=height,
            metadata_json={
                "adapter": metadata_json.get("adapter"),
                "job_id": job.id,
                "kind": "mask",
            },
        )
        output_artifact_ids.append(mask_artifact_id)
        append_job_log(job, f"Generated mask artifact {mask_artifact_id}")
    append_job_log(job, f"Generated artifact {artifact_id}")
    return output_artifact_ids


class JobOutcome(StrEnum):
    IDLE = "idle"  # nothing ready to claim
    SUCCEEDED = "succeeded"
    RETRYING = "retrying"  # attempt failed, job re-queued with backoff
    FAILED = "failed"  # attempt failed, job is terminal
    LEASE_LOST = "lease_lost"  # another worker/reaper took the job; our result discarded
    ERROR = "error"  # infrastructure problem (e.g. database unavailable)


def _safe_rollback(db: Session) -> None:
    try:
        db.rollback()
    except Exception as rollback_exc:
        worker_logger.warning("worker_rollback_failed error=%s", rollback_exc)


def _discard_artifact_files(artifact_ids: list[str]) -> None:
    if not artifact_ids:
        return
    store = get_artifact_store()
    for artifact_id in artifact_ids:
        try:
            store.delete(artifact_id)
        except Exception as exc:
            worker_logger.warning(
                "worker_artifact_cleanup_failed artifact_id=%s error=%s", artifact_id, exc
            )


def process_next_job(
    *, settings: QueueSettings | None = None, worker_id: str | None = None
) -> JobOutcome:
    """Reap expired leases, then claim and process at most one job."""
    settings = settings or QueueSettings.from_env()
    worker_id = worker_id or WORKER_ID
    session_local = get_session_local()
    db = session_local()
    try:
        try:
            reaped = reap_expired_leases(db, settings=settings)
            if reaped:
                worker_logger.warning("worker_reaped_expired_leases job_ids=%s", ",".join(reaped))
            job = claim_next_job(db, worker_id=worker_id, settings=settings)
        except Exception as exc:
            _safe_rollback(db)
            worker_logger.exception("worker_claim_error error=%s", exc)
            return JobOutcome.ERROR

        if job is None:
            worker_logger.debug("worker_queue_empty")
            return JobOutcome.IDLE

        # From here the job row is only written through fenced UPDATEs (job_queue);
        # detach it so local log/field changes are never flushed implicitly.
        db.expunge(job)
        written: list[str] = []
        with LeaseKeeper(
            session_local, job_id=job.id, worker_id=worker_id, settings=settings
        ) as lease:
            try:
                output_ids = _execute_job(db, job, written)
            except Exception as exc:
                _safe_rollback(db)
                _discard_artifact_files(written)
                retryable = isinstance(exc, RetryableJobError)
                try:
                    status = fail_job(
                        db,
                        job_id=job.id,
                        worker_id=worker_id,
                        attempts=job.attempts,
                        max_attempts=job.max_attempts,
                        error=str(exc) or exc.__class__.__name__,
                        logs=list(job.logs_json or []),
                        retryable=retryable,
                        settings=settings,
                    )
                except Exception as update_exc:
                    _safe_rollback(db)
                    worker_logger.warning(
                        "worker_failed_status_update_error job_id=%s error=%s",
                        job.id,
                        update_exc,
                    )
                    return JobOutcome.ERROR
                worker_logger.warning(
                    "worker_job_error job_id=%s scene_id=%s attempt=%s/%s retryable=%s "
                    "status=%s error=%s",
                    job.id,
                    job.scene_id,
                    job.attempts,
                    job.max_attempts,
                    retryable,
                    status,
                    exc,
                    exc_info=not retryable,
                )
                if status is None:
                    return JobOutcome.LEASE_LOST
                return JobOutcome.RETRYING if status == "QUEUED" else JobOutcome.FAILED

            append_job_log(job, "Job completed successfully")
            committed = not lease.lost.is_set() and complete_job(
                db,
                job_id=job.id,
                worker_id=worker_id,
                output_artifact_ids=output_ids,
                logs=list(job.logs_json or []),
            )
        if not committed:
            _safe_rollback(db)
            _discard_artifact_files(written)
            worker_logger.warning(
                "worker_lease_lost job_id=%s; result discarded (job was re-queued)", job.id
            )
            return JobOutcome.LEASE_LOST

        worker_logger.info("worker_job_processed job_id=%s scene_id=%s", job.id, job.scene_id)
        return JobOutcome.SUCCEEDED
    finally:
        try:
            db.close()
        except Exception as close_exc:
            worker_logger.warning("worker_session_close_failed error=%s", close_exc)


def process_one_job() -> bool:
    """Process at most one job. True only if a job ran and succeeded."""
    return process_next_job() is JobOutcome.SUCCEEDED


def run_forever(
    interval_seconds: int = 10,
    poll_jobs: bool = False,
    stop_event: threading.Event | None = None,
) -> None:
    """Poll for jobs until ``stop_event`` is set.

    Ready jobs are processed back to back; the worker sleeps only when idle. A stop
    request lets the current job finish (its lease covers it if the process is
    killed anyway) and then exits.
    """
    stop = stop_event or threading.Event()
    settings = QueueSettings.from_env()
    worker_logger.info(
        "worker_started worker_id=%s lease_seconds=%s", WORKER_ID, settings.lease_seconds
    )
    while not stop.is_set():
        run_once()
        if poll_jobs:
            while not stop.is_set():
                outcome = process_next_job(settings=settings)
                if outcome in (JobOutcome.IDLE, JobOutcome.ERROR):
                    break
        stop.wait(interval_seconds)
    worker_logger.info("worker_stopped worker_id=%s", WORKER_ID)


def _install_stop_handlers(stop: threading.Event) -> None:
    def request_stop(signum: int, _frame: object) -> None:
        worker_logger.info(
            "worker_shutdown_requested signal=%s; finishing current job",
            signal.Signals(signum).name,
        )
        stop.set()

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="AI Image Composer worker")
    parser.add_argument("--once", action="store_true", help="Run one heartbeat and exit")
    parser.add_argument(
        "--run-job-once", action="store_true", help="Claim and process one queued job"
    )
    parser.add_argument(
        "--poll-jobs", action="store_true", help="Poll for queued jobs while running"
    )
    parser.add_argument(
        "--interval",
        type=int,
        default=10,
        help="Seconds to sleep when the queue is idle",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if args.once:
        run_once()
        return
    if args.run_job_once:
        process_one_job()
        return
    stop = threading.Event()
    _install_stop_handlers(stop)
    run_forever(interval_seconds=args.interval, poll_jobs=args.poll_jobs, stop_event=stop)


if __name__ == "__main__":
    main()
