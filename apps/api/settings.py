"""Runtime settings read from the environment."""

import os


def default_job_max_attempts() -> int:
    try:
        return min(10, max(1, int(os.getenv("AIIC_JOB_MAX_ATTEMPTS", "3"))))
    except ValueError:
        return 3


DEFAULT_JOB_MAX_ATTEMPTS = default_job_max_attempts()
