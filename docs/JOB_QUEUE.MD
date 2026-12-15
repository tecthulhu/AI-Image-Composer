# Job Queue

Generation jobs live in the Postgres `jobs` table. The API queues them and one or more workers (`apps/worker`) claim and run them. The queue logic is in `apps/worker/job_queue.py`.

## Lifecycle

```
QUEUED ──claim──▶ RUNNING ──▶ SUCCEEDED
  ▲                  │
  │  retryable error │  non-retryable error, or attempts used up
  └──── backoff ◀────┼──────────────────▶ FAILED
                     │
        lease expired (worker died) ─▶ QUEUED again, or FAILED if attempts used up

QUEUED ──POST /jobs/{id}/cancel──▶ CANCELED
```

## Guarantees

- **Each attempt runs on exactly one worker.** Claiming is a conditional `UPDATE ... WHERE status = 'QUEUED'`. On Postgres the scan also uses `FOR UPDATE SKIP LOCKED`, so workers don't contend for the same rows. Covered by `test_concurrent_workers_claim_each_job_exactly_once`, which runs on Postgres in CI.
- **A dead worker doesn't strand its job.** A claimed job holds a lease (`worker_id`, `lease_expires_at`) that a background thread renews while the job runs. If the worker is killed, runs out of memory, or loses its host, the lease lapses. The next worker poll re-queues the job (with backoff), or fails it once `max_attempts` is used up.
- **A stale worker can't overwrite a newer attempt.** Completion and failure writes only apply while the job is still `RUNNING` and owned by the writing worker. If the lease was lost, the result is discarded: the database changes are rolled back and the artifact files are deleted.
- **Failed attempts leave nothing behind.** Artifact rows are committed in the same transaction as `SUCCEEDED`. Files written by an attempt that doesn't commit are deleted. Progress logs are kept on failure.
- **Dependencies.** A job with `depends_on_job_ids` is claimable only after every dependency has `SUCCEEDED`. If a dependency `FAILED` (or was `CANCELED`), the dependent job is settled as `FAILED` (or `CANCELED`) without running. The editor's render pipeline uses this: the composite depends on every object render, and refine depends on the composite.
- **Clean shutdown.** SIGTERM or SIGINT lets the current job finish, and then the worker exits. Compose gives the worker a 2-minute `stop_grace_period`. A job killed after that is recovered through its lease.

## Retries

Only failures raised as `RetryableJobError` are retried. The SD WebUI adapter raises it for connection errors, timeouts, HTTP 429 and HTTP 5xx, i.e. a server that is down, overloaded, or still loading a model. Everything else (bad input, unsupported job type, HTTP 4xx) fails immediately. Backoff is `base * 2^(attempt-1)` seconds, capped at the maximum. While a retry is pending, `available_at` shows when the job becomes claimable again.

## API

- `POST /jobs` accepts `depends_on_job_ids` (jobs in the same scene; at most 100) and `max_attempts` (1–10).
- `POST /jobs/{id}/cancel` cancels a `QUEUED` job. Any other state returns `409`.
- `JobRead` includes `attempts`, `max_attempts`, `available_at` and `depends_on_job_ids`.

## Configuration

| Variable                             | Default        | Used by | Meaning                             |
| ------------------------------------ | -------------- | ------- | ----------------------------------- |
| `AIIC_JOB_MAX_ATTEMPTS`              | `3`            | API     | Default attempts for new jobs       |
| `AIIC_WORKER_LEASE_SECONDS`          | `300`          | worker  | Lease length; renewed every lease/5 |
| `AIIC_JOB_RETRY_BACKOFF_SECONDS`     | `5`            | worker  | Backoff base                        |
| `AIIC_JOB_RETRY_BACKOFF_MAX_SECONDS` | `300`          | worker  | Backoff cap                         |
| `AIIC_WORKER_ID`                     | `hostname:pid` | worker  | Identity recorded on claimed jobs   |

The lease must comfortably exceed the time a single job can block between heartbeats. Heartbeats run on their own thread, so this only matters if the process stalls entirely.

## Throughput

A worker processes ready jobs back to back and sleeps for `--interval` only when the queue is idle. To scale, run more workers: `docker compose -f docker-compose.full.yml up -d --scale worker=3`.
