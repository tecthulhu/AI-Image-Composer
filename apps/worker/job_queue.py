"""Postgres-backed job queue primitives: claim, lease, heartbeat, reap, settle.

Reliability model
-----------------
* **Claim** picks the highest-priority ready QUEUED job and flips it to RUNNING
  with a conditional ``UPDATE ... WHERE status = 'QUEUED'``. On Postgres the
  candidate scan also uses ``FOR UPDATE SKIP LOCKED`` so concurrent workers do
  not contend on the same rows; the conditional update keeps it correct on any
  database.
* **Lease**: a claimed job carries ``worker_id`` and ``lease_expires_at``. A
  heartbeat thread extends the lease while the job runs. If a worker dies
  (SIGKILL, OOM, lost host), the lease lapses and the **reaper** re-queues the
  job, or fails it once ``max_attempts`` is used up.
* **Fencing**: every terminal write is conditional on the job still being
  RUNNING *and* owned by this worker. A worker that lost its lease (and whose
  job was re-queued and possibly re-claimed) cannot overwrite the newer attempt.
* **Retry**: retryable failures (see ``RetryableJobError``) go back to QUEUED
  with exponential backoff via ``available_at``; other failures are terminal.
* **Dependencies**: a job is not claimable until every job in
  ``depends_on_job_ids`` has SUCCEEDED. If a dependency FAILED or was
  CANCELED, the dependent job is settled the same way without running.
"""

from __future__ import annotations

import logging
import os
import socket
import threading
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from apps.api.db import models as db_models
from sqlalchemy import and_, asc, desc, or_, select, update
from sqlalchemy.orm import Session

Job = db_models.Job
logger = logging.getLogger("aiic.worker.queue")

TERMINAL_STATUSES = frozenset({"SUCCEEDED", "FAILED", "CANCELED"})
CLAIM_SCAN_LIMIT = 50


class RetryableJobError(RuntimeError):
    """A failure that may succeed on a later attempt (e.g. a model server is busy)."""


def _env_int(name: str, default: int, minimum: int) -> int:
    try:
        return max(minimum, int(os.getenv(name, str(default))))
    except ValueError:
        return default


@dataclass(frozen=True)
class QueueSettings:
    lease_seconds: int = 300
    heartbeat_seconds: float = 60
    backoff_base_seconds: int = 5
    backoff_max_seconds: int = 300

    @classmethod
    def from_env(cls) -> QueueSettings:
        lease = _env_int("AIIC_WORKER_LEASE_SECONDS", 300, minimum=10)
        return cls(
            lease_seconds=lease,
            heartbeat_seconds=max(1, lease // 5),
            backoff_base_seconds=_env_int("AIIC_JOB_RETRY_BACKOFF_SECONDS", 5, minimum=0),
            backoff_max_seconds=_env_int("AIIC_JOB_RETRY_BACKOFF_MAX_SECONDS", 300, minimum=0),
        )

    def backoff_for(self, attempts: int) -> timedelta:
        seconds = self.backoff_base_seconds * (2 ** max(0, attempts - 1))
        return timedelta(seconds=min(seconds, self.backoff_max_seconds))


def default_worker_id() -> str:
    return os.getenv("AIIC_WORKER_ID") or f"{socket.gethostname()}:{os.getpid()}"


def utcnow() -> datetime:
    return datetime.now(UTC)


def _as_utc(value: datetime | None) -> datetime | None:
    # SQLite returns naive datetimes; values are always written as UTC.
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def _with_log(logs: object, message: str) -> list[str]:
    return [*(logs if isinstance(logs, list) else []), message]


def _dependency_blocker(db: Session, job: db_models.Job) -> tuple[str, str] | None:
    """Return (terminal_status, reason) if a dependency failed/canceled, else None."""
    dep_ids = [d for d in (job.depends_on_job_ids or []) if isinstance(d, str)]
    if not dep_ids:
        return None
    rows = db.execute(select(Job.id, Job.status).where(Job.id.in_(dep_ids))).all()
    statuses = dict(rows)
    for dep_id in dep_ids:
        status = statuses.get(dep_id)
        if status is None:
            return "FAILED", f"Dependency {dep_id} no longer exists"
        if status in {"FAILED", "CANCELED"}:
            settled = "CANCELED" if status == "CANCELED" else "FAILED"
            return settled, f"Dependency {dep_id} {status.lower()}"
    return None


def _dependencies_succeeded(db: Session, job: db_models.Job) -> bool:
    dep_ids = [d for d in (job.depends_on_job_ids or []) if isinstance(d, str)]
    if not dep_ids:
        return True
    succeeded = db.execute(
        select(Job.id).where(Job.id.in_(dep_ids), Job.status == "SUCCEEDED")
    ).all()
    return len(succeeded) == len(set(dep_ids))


def claim_next_job(
    db: Session,
    *,
    worker_id: str,
    settings: QueueSettings,
    now: datetime | None = None,
) -> db_models.Job | None:
    """Atomically claim the next ready job, or return None if nothing is ready."""
    now = now or utcnow()
    stmt = (
        select(Job)
        .where(Job.status == "QUEUED", or_(Job.available_at.is_(None), Job.available_at <= now))
        .order_by(desc(Job.priority), asc(Job.created_at), asc(Job.id))
        .limit(CLAIM_SCAN_LIMIT)
    )
    if db.get_bind().dialect.name == "postgresql":
        stmt = stmt.with_for_update(skip_locked=True)

    for candidate in db.execute(stmt).scalars().all():
        blocker = _dependency_blocker(db, candidate)
        if blocker is not None:
            settled_status, reason = blocker
            db.execute(
                update(Job)
                .where(Job.id == candidate.id, Job.status == "QUEUED")
                .values(
                    status=settled_status,
                    error=reason,
                    finished_at=now,
                    logs_json=_with_log(candidate.logs_json, f"Not run: {reason}"),
                )
            )
            continue
        if not _dependencies_succeeded(db, candidate):
            continue

        result = db.execute(
            update(Job)
            .where(Job.id == candidate.id, Job.status == "QUEUED")
            .values(
                status="RUNNING",
                worker_id=worker_id,
                attempts=Job.attempts + 1,
                started_at=now,
                lease_expires_at=now + timedelta(seconds=settings.lease_seconds),
                error=None,
                logs_json=_with_log(
                    candidate.logs_json,
                    f"Job claimed by worker {worker_id} (attempt {candidate.attempts + 1})",
                ),
            )
            .execution_options(synchronize_session=False)
        )
        if result.rowcount == 1:
            db.commit()
            claimed = db.get(Job, candidate.id, populate_existing=True)
            return claimed

    db.commit()  # persist dependency settlements and release row locks
    return None


def extend_lease(db: Session, *, job_id: str, worker_id: str, settings: QueueSettings) -> bool:
    """Push the lease forward. Returns False if this worker no longer owns the job."""
    result = db.execute(
        update(Job)
        .where(Job.id == job_id, Job.status == "RUNNING", Job.worker_id == worker_id)
        .values(lease_expires_at=utcnow() + timedelta(seconds=settings.lease_seconds))
    )
    db.commit()
    return result.rowcount == 1


def reap_expired_leases(
    db: Session, *, settings: QueueSettings, now: datetime | None = None
) -> list[str]:
    """Re-queue (or fail) RUNNING jobs whose worker stopped renewing the lease."""
    now = now or utcnow()
    expired = (
        db.execute(
            select(Job).where(
                Job.status == "RUNNING",
                or_(Job.lease_expires_at.is_(None), Job.lease_expires_at < now),
            )
        )
        .scalars()
        .all()
    )
    reaped: list[str] = []
    for job in expired:
        lease = _as_utc(job.lease_expires_at)
        if lease is None:
            # Legacy RUNNING row without a lease: give it one lease period from its start.
            started = _as_utc(job.started_at) or now
            if started + timedelta(seconds=settings.lease_seconds) >= now:
                continue
        owner = job.worker_id
        if job.attempts < job.max_attempts:
            values = {
                "status": "QUEUED",
                "worker_id": None,
                "lease_expires_at": None,
                "available_at": now + settings.backoff_for(job.attempts),
                "error": f"Lease expired (worker {owner}); re-queued",
                "logs_json": _with_log(
                    job.logs_json,
                    f"Lease held by {owner} expired; re-queued after attempt {job.attempts}",
                ),
            }
        else:
            values = {
                "status": "FAILED",
                "worker_id": None,
                "lease_expires_at": None,
                "finished_at": now,
                "error": f"Lease expired after {job.attempts} attempt(s); giving up",
                "logs_json": _with_log(
                    job.logs_json, f"Lease held by {owner} expired; no attempts left"
                ),
            }
        result = db.execute(
            update(Job)
            .where(
                Job.id == job.id,
                Job.status == "RUNNING",
                Job.lease_expires_at.is_(None)
                if job.lease_expires_at is None
                else Job.lease_expires_at == job.lease_expires_at,
            )
            .values(**values)
        )
        if result.rowcount == 1:
            reaped.append(job.id)
    db.commit()
    return reaped


def _owned_by(job_id: str, worker_id: str):
    return and_(Job.id == job_id, Job.status == "RUNNING", Job.worker_id == worker_id)


def complete_job(
    db: Session,
    *,
    job_id: str,
    worker_id: str,
    output_artifact_ids: list[str],
    logs: list[str],
) -> bool:
    """Mark SUCCEEDED in the caller's transaction and commit. False if lease was lost."""
    result = db.execute(
        update(Job)
        .where(_owned_by(job_id, worker_id))
        .values(
            status="SUCCEEDED",
            finished_at=utcnow(),
            output_artifact_ids=output_artifact_ids,
            logs_json=logs,
            error=None,
            worker_id=None,
            lease_expires_at=None,
        )
    )
    if result.rowcount != 1:
        db.rollback()
        return False
    db.commit()
    return True


def fail_job(
    db: Session,
    *,
    job_id: str,
    worker_id: str,
    attempts: int,
    max_attempts: int,
    error: str,
    logs: list[str],
    retryable: bool,
    settings: QueueSettings,
) -> str | None:
    """Settle a failed attempt. Returns the new status, or None if the lease was lost."""
    now = utcnow()
    if retryable and attempts < max_attempts:
        backoff = settings.backoff_for(attempts)
        values = {
            "status": "QUEUED",
            "available_at": now + backoff,
            "logs_json": [
                *logs,
                f"Attempt {attempts}/{max_attempts} failed (retryable): {error}; "
                f"retrying in {int(backoff.total_seconds())}s",
            ],
        }
    else:
        reason = "not retryable" if not retryable else f"{attempts} attempt(s) exhausted"
        values = {
            "status": "FAILED",
            "finished_at": now,
            "logs_json": [*logs, f"Job failed ({reason}): {error}"],
        }
    result = db.execute(
        update(Job)
        .where(_owned_by(job_id, worker_id))
        .values(error=error[:4000], worker_id=None, lease_expires_at=None, **values)
    )
    db.commit()
    return values["status"] if result.rowcount == 1 else None


class LeaseKeeper:
    """Background thread that renews a job's lease while it is being processed."""

    def __init__(self, session_factory, *, job_id: str, worker_id: str, settings: QueueSettings):
        self._session_factory = session_factory
        self._job_id = job_id
        self._worker_id = worker_id
        self._settings = settings
        self._stop = threading.Event()
        self.lost = threading.Event()
        self._thread = threading.Thread(target=self._run, name=f"lease-{job_id}", daemon=True)

    def __enter__(self) -> LeaseKeeper:
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    def _run(self) -> None:
        while not self._stop.wait(self._settings.heartbeat_seconds):
            try:
                with self._session_factory() as db:
                    if not extend_lease(
                        db, job_id=self._job_id, worker_id=self._worker_id, settings=self._settings
                    ):
                        self.lost.set()
                        return
            except Exception as exc:
                # Keep trying: the lease has slack (renewed every lease/5).
                logger.warning("worker_lease_renewal_failed job_id=%s error=%s", self._job_id, exc)
