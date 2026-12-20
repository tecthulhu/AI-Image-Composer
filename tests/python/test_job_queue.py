"""Job queue reliability: claiming, leases, reaping, retries, dependencies, fencing."""

import threading
import time
from datetime import timedelta
from pathlib import Path

import pytest
from _testdb import TEST_DATABASE_URL_ENV, create_test_engine, dispose_test_engine
from apps.api.db import models as db_models
from apps.api.services.artifact_store import LocalArtifactStore
from apps.worker import imaging, job_queue, worker
from apps.worker.job_queue import QueueSettings, RetryableJobError
from apps.worker.model_adapters import AdapterResult
from PIL import Image
from sqlalchemy.orm import sessionmaker

SETTINGS = QueueSettings(
    lease_seconds=60, heartbeat_seconds=60, backoff_base_seconds=5, backoff_max_seconds=60
)


@pytest.fixture()
def session_local():
    engine = create_test_engine()
    factory = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    with factory() as session:
        session.add(db_models.Project(id="proj_q", name="Queue Project", description=None))
        session.add(
            db_models.Scene(
                id="scene_q",
                project_id="proj_q",
                title="Queue Scene",
                overarching_prompt="",
                style_preset="default",
                seed_policy="per_job",
            )
        )
        session.commit()
    yield factory
    dispose_test_engine(engine)


@pytest.fixture()
def wired_worker(monkeypatch, tmp_path: Path, session_local):
    store = LocalArtifactStore(tmp_path / "artifacts")
    monkeypatch.setattr(worker, "get_session_local", lambda: session_local)
    monkeypatch.setattr(worker, "get_artifact_store", lambda: store)
    return store


def _add_job(session_local, job_id: str, **overrides) -> None:
    values = {
        "id": job_id,
        "scene_id": "scene_q",
        "job_type": "SKETCH",
        "status": "QUEUED",
        "priority": 0,
        "input_json": {},
        "output_artifact_ids": [],
        "logs_json": [],
        "attempts": 0,
        "max_attempts": 3,
        "depends_on_job_ids": [],
    }
    values.update(overrides)
    with session_local() as session:
        session.add(db_models.Job(**values))
        session.commit()


def _job(session_local, job_id: str) -> db_models.Job:
    with session_local() as session:
        job = session.get(db_models.Job, job_id)
        assert job is not None
        session.expunge(job)
        return job


def _claim(session_local, worker_id: str = "w1"):
    with session_local() as session:
        job = job_queue.claim_next_job(session, worker_id=worker_id, settings=SETTINGS)
        return None if job is None else job.id


# --- claiming -------------------------------------------------------------------------


def test_claim_sets_lease_owner_and_attempt(session_local) -> None:
    _add_job(session_local, "job_a")

    assert _claim(session_local, "w1") == "job_a"

    job = _job(session_local, "job_a")
    assert job.status == "RUNNING"
    assert job.worker_id == "w1"
    assert job.attempts == 1
    assert job.lease_expires_at is not None
    assert any("claimed by worker w1" in line for line in job.logs_json)


def test_claim_never_hands_out_the_same_job_twice(session_local) -> None:
    _add_job(session_local, "job_a")
    _add_job(session_local, "job_b")

    claimed = [_claim(session_local, f"w{i}") for i in range(3)]

    assert sorted(c for c in claimed if c) == ["job_a", "job_b"]
    assert claimed[2] is None


def test_claim_respects_priority_then_age(session_local) -> None:
    _add_job(session_local, "job_low", priority=0)
    _add_job(session_local, "job_high", priority=50)

    assert _claim(session_local) == "job_high"
    assert _claim(session_local) == "job_low"


def test_claim_skips_jobs_in_backoff(session_local) -> None:
    _add_job(session_local, "job_later", available_at=job_queue.utcnow() + timedelta(seconds=30))

    assert _claim(session_local) is None


@pytest.mark.skipif(
    not __import__("os").getenv(TEST_DATABASE_URL_ENV, "").startswith("postgresql"),
    reason="real row-locking concurrency needs Postgres",
)
def test_concurrent_workers_claim_each_job_exactly_once(session_local) -> None:
    job_ids = [f"job_{i:02d}" for i in range(40)]
    for job_id in job_ids:
        _add_job(session_local, job_id)

    claims: list[str] = []
    lock = threading.Lock()
    start = threading.Barrier(8)

    def claimer(worker_id: str) -> None:
        start.wait()
        while True:
            job_id = _claim(session_local, worker_id)
            if job_id is None:
                return
            with lock:
                claims.append(job_id)

    threads = [threading.Thread(target=claimer, args=(f"w{i}",)) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert sorted(claims) == job_ids  # every job claimed, none twice


# --- dependencies ---------------------------------------------------------------------


def test_dependent_job_waits_until_dependencies_succeed(session_local) -> None:
    _add_job(session_local, "job_render")
    _add_job(
        session_local,
        "job_composite",
        job_type="FINAL_COMPOSITE",
        priority=99,
        depends_on_job_ids=["job_render"],
    )

    # Higher-priority composite is skipped while its render is outstanding.
    assert _claim(session_local) == "job_render"
    assert _claim(session_local) is None

    with session_local() as session:
        assert job_queue.complete_job(
            session, job_id="job_render", worker_id="w1", output_artifact_ids=[], logs=[]
        )

    assert _claim(session_local) == "job_composite"


@pytest.mark.parametrize(
    ("dependency_status", "expected"), [("FAILED", "FAILED"), ("CANCELED", "CANCELED")]
)
def test_dependent_job_is_settled_when_dependency_does_not_succeed(
    session_local, dependency_status: str, expected: str
) -> None:
    _add_job(session_local, "job_render", status=dependency_status)
    _add_job(session_local, "job_composite", depends_on_job_ids=["job_render"])

    assert _claim(session_local) is None

    job = _job(session_local, "job_composite")
    assert job.status == expected
    assert "job_render" in (job.error or "")


# --- leases and reaping ---------------------------------------------------------------


def test_reaper_requeues_expired_lease_with_backoff(session_local) -> None:
    _add_job(session_local, "job_a")
    _claim(session_local, "dead-worker")
    later = job_queue.utcnow() + timedelta(seconds=SETTINGS.lease_seconds + 1)

    with session_local() as session:
        reaped = job_queue.reap_expired_leases(session, settings=SETTINGS, now=later)

    assert reaped == ["job_a"]
    job = _job(session_local, "job_a")
    assert job.status == "QUEUED"
    assert job.worker_id is None
    assert job.attempts == 1
    assert job.available_at is not None
    assert "dead-worker" in (job.error or "")


def test_reaper_fails_job_when_attempts_are_exhausted(session_local) -> None:
    _add_job(session_local, "job_a", attempts=2, max_attempts=3)
    _claim(session_local, "dead-worker")  # attempt 3 of 3
    later = job_queue.utcnow() + timedelta(seconds=SETTINGS.lease_seconds + 1)

    with session_local() as session:
        job_queue.reap_expired_leases(session, settings=SETTINGS, now=later)

    job = _job(session_local, "job_a")
    assert job.status == "FAILED"
    assert job.finished_at is not None


def test_reaper_leaves_live_leases_alone(session_local) -> None:
    _add_job(session_local, "job_a")
    _claim(session_local)

    with session_local() as session:
        assert job_queue.reap_expired_leases(session, settings=SETTINGS) == []

    assert _job(session_local, "job_a").status == "RUNNING"


def test_lease_keeper_extends_lease_and_detects_loss(session_local) -> None:
    _add_job(session_local, "job_a")
    _claim(session_local, "w1")
    initial = _job(session_local, "job_a").lease_expires_at
    fast = QueueSettings(lease_seconds=60, heartbeat_seconds=0.05)

    with job_queue.LeaseKeeper(session_local, job_id="job_a", worker_id="w1", settings=fast) as k:
        time.sleep(0.3)
        assert not k.lost.is_set()
    assert _job(session_local, "job_a").lease_expires_at > initial

    with job_queue.LeaseKeeper(session_local, job_id="job_a", worker_id="w2", settings=fast) as k:
        assert k.lost.wait(2)  # w2 never owned it


def test_completion_is_fenced_to_the_lease_owner(session_local) -> None:
    _add_job(session_local, "job_a")
    _claim(session_local, "w1")

    with session_local() as session:
        assert not job_queue.complete_job(
            session, job_id="job_a", worker_id="w2", output_artifact_ids=["x"], logs=[]
        )

    job = _job(session_local, "job_a")
    assert job.status == "RUNNING"
    assert job.output_artifact_ids == []


# --- worker integration ---------------------------------------------------------------


def _failing_adapter(exc: Exception):
    class Adapter:
        def render(self, **_kwargs):
            raise exc

    return lambda _job_type: Adapter()


def test_retryable_failure_requeues_with_backoff_then_fails_when_exhausted(
    monkeypatch, wired_worker, session_local
) -> None:
    monkeypatch.setattr(
        worker, "resolve_adapter", _failing_adapter(RetryableJobError("model loading"))
    )
    _add_job(session_local, "job_a", max_attempts=2)

    assert worker.process_next_job(settings=SETTINGS) is worker.JobOutcome.RETRYING
    job = _job(session_local, "job_a")
    assert job.status == "QUEUED"
    assert job.attempts == 1
    assert job.available_at is not None
    assert "model loading" in (job.error or "")
    assert any("retrying in 5s" in line for line in job.logs_json)

    with session_local() as session:  # skip the backoff wait
        session.get(db_models.Job, "job_a").available_at = None
        session.commit()

    assert worker.process_next_job(settings=SETTINGS) is worker.JobOutcome.FAILED
    job = _job(session_local, "job_a")
    assert job.status == "FAILED"
    assert job.attempts == 2


def test_non_retryable_failure_fails_immediately_and_keeps_progress_logs(
    monkeypatch, wired_worker, session_local
) -> None:
    monkeypatch.setattr(worker, "resolve_adapter", _failing_adapter(ValueError("bad input")))
    _add_job(session_local, "job_a", max_attempts=3)

    assert worker.process_next_job(settings=SETTINGS) is worker.JobOutcome.FAILED

    job = _job(session_local, "job_a")
    assert job.status == "FAILED"
    assert job.attempts == 1
    assert any("Processing job job_a" in line for line in job.logs_json)
    assert any("not retryable" in line for line in job.logs_json)


def test_lost_lease_discards_result_and_artifact_files(
    monkeypatch, wired_worker, session_local
) -> None:
    def adapter_that_loses_lease(_job_type):
        class Adapter:
            def render(self, **_kwargs):
                # While "rendering", the reaper re-queues the job and another worker claims it.
                with session_local() as session:
                    job = session.get(db_models.Job, "job_a")
                    job.worker_id = "other-worker"
                    session.commit()
                png = imaging.image_to_png_bytes(Image.new("RGBA", (4, 4)))
                return AdapterResult(
                    png_bytes=png, width=4, height=4, subtype="WIRE", adapter_name="test"
                )

        return Adapter()

    monkeypatch.setattr(worker, "resolve_adapter", adapter_that_loses_lease)
    _add_job(session_local, "job_a")

    assert worker.process_next_job(settings=SETTINGS) is worker.JobOutcome.LEASE_LOST

    job = _job(session_local, "job_a")
    assert job.worker_id == "other-worker"  # the newer owner's state is untouched
    assert job.output_artifact_ids == []
    assert list(wired_worker.root.glob("art_*")) == []  # our files were cleaned up
    with session_local() as session:
        assert session.query(db_models.Artifact).count() == 0


def test_run_forever_drains_queue_and_stops_on_request(wired_worker, session_local) -> None:
    for i in range(3):
        _add_job(session_local, f"job_{i}")
    stop = threading.Event()
    thread = threading.Thread(
        target=worker.run_forever,
        kwargs={"interval_seconds": 30, "poll_jobs": True, "stop_event": stop},
    )
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if all(_job(session_local, f"job_{i}").status == "SUCCEEDED" for i in range(3)):
                break
            time.sleep(0.05)
        # All three ran back to back, without waiting out the 30s idle interval.
        assert all(_job(session_local, f"job_{i}").status == "SUCCEEDED" for i in range(3))
    finally:
        stop.set()
        thread.join(timeout=5)
    assert not thread.is_alive()
