"""Request middleware: request ids, structured access logs, rate limiting."""

import time
from collections.abc import Awaitable, Callable
from uuid import uuid4

from apps.api.observability import api_logger
from apps.api.services.rate_limiter import RateLimiter
from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.responses import Response

rate_limiter = RateLimiter.from_env()


def reset_rate_limiter_state() -> None:
    rate_limiter.reset()


def resolve_request_id(request: Request) -> str:
    header_value = request.headers.get("x-request-id")
    if isinstance(header_value, str):
        candidate = header_value.strip()
        if candidate:
            return candidate[:128]
    return f"req_{uuid4().hex[:16]}"


async def enforce_rate_limit(  # registered in main.py
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    request_id = resolve_request_id(request)
    started_at = time.perf_counter()
    method = request.method
    path = request.url.path
    client_host = request.client.host if request.client else "unknown"
    decision = rate_limiter.evaluate(client_id=client_host, path=path)
    if not decision.allowed:
        headers = {
            "X-RateLimit-Limit": str(decision.limit),
            "X-RateLimit-Remaining": "0",
            "X-Request-ID": request_id,
        }
        if decision.retry_after_seconds is not None:
            headers["Retry-After"] = str(decision.retry_after_seconds)
        duration_ms = int((time.perf_counter() - started_at) * 1000)
        api_logger.warning(
            "request_blocked method=%s path=%s status=%s client=%s request_id=%s duration_ms=%s",
            method,
            path,
            429,
            client_host,
            request_id,
            duration_ms,
        )
        return JSONResponse(
            status_code=429,
            content={"detail": "Rate limit exceeded. Please retry later."},
            headers=headers,
        )

    try:
        response = await call_next(request)
    except Exception:
        duration_ms = int((time.perf_counter() - started_at) * 1000)
        api_logger.exception(
            "request_error method=%s path=%s client=%s request_id=%s duration_ms=%s",
            method,
            path,
            client_host,
            request_id,
            duration_ms,
        )
        raise

    response.headers["X-Request-ID"] = request_id
    if rate_limiter.enabled and not rate_limiter.is_exempt(request.url.path):
        response.headers["X-RateLimit-Limit"] = str(decision.limit)
        response.headers["X-RateLimit-Remaining"] = str(decision.remaining)
    duration_ms = int((time.perf_counter() - started_at) * 1000)
    api_logger.info(
        "request_complete method=%s path=%s status=%s client=%s request_id=%s duration_ms=%s",
        method,
        path,
        response.status_code,
        client_host,
        request_id,
        duration_ms,
    )
    return response
