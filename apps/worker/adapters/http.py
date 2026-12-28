"""Minimal HTTP helpers with consistent error classification for backends.

Connection failures, timeouts, 429 and 5xx raise RetryableJobError (the job queue
retries those with backoff); other HTTP errors raise RuntimeError (terminal).
Response bodies are size-bounded.
"""

from __future__ import annotations

import json
from urllib import error, request
from urllib.parse import urlparse

from apps.worker.job_queue import RetryableJobError

MAX_ERROR_DETAIL_BYTES = 2048
MAX_RESPONSE_BYTES = 64 * 1024 * 1024


def validate_base_url(base_url: str, *, setting: str) -> str:
    parsed = urlparse(base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"{setting} must be an absolute http(s) URL")
    return base_url.rstrip("/")


def _read_bounded(response, limit: int) -> bytes:
    data = response.read(limit + 1)
    if len(data) > limit:
        raise RuntimeError(f"Response exceeded {limit} bytes")
    return data


def http_request(
    url: str,
    *,
    method: str = "GET",
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: float,
    service: str,
    max_bytes: int = MAX_RESPONSE_BYTES,
) -> bytes:
    req = request.Request(url=url, method=method, data=body, headers=headers or {})
    try:
        # The base URL is validated (http/https only) by validate_base_url.
        with request.urlopen(req, timeout=timeout) as response:  # nosec B310
            return _read_bounded(response, max_bytes)
    except error.HTTPError as exc:
        detail = exc.read(MAX_ERROR_DETAIL_BYTES).decode("utf-8", errors="replace")
        message = f"{service} request failed ({exc.code}): {detail}"
        if exc.code == 429 or exc.code >= 500:
            raise RetryableJobError(message) from exc
        raise RuntimeError(message) from exc
    except (error.URLError, TimeoutError, ConnectionError) as exc:
        # Server down, still loading a model, or too slow: worth another attempt.
        raise RetryableJobError(f"{service} unreachable: {exc}") from exc


def http_json(url: str, *, payload: object | None = None, method: str | None = None, **kwargs):
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json"} if body is not None else {}
    raw = http_request(
        url,
        method=method or ("POST" if body is not None else "GET"),
        body=body,
        headers=headers,
        **kwargs,
    )
    try:
        return json.loads(raw.decode("utf-8")) if raw else None
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"{kwargs.get('service', 'Backend')} returned invalid JSON: {exc}"
        ) from exc
