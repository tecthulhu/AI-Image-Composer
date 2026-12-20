"""FastAPI application assembly: lifespan, middleware and routers.

Endpoints live in apps/api/routers/, persistence helpers in apps/api/services/, and
ORM-to-response conversions in apps/api/serializers.py.
"""

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from apps.api.middleware import enforce_rate_limit, reset_rate_limiter_state
from apps.api.observability import api_logger
from apps.api.routers import artifacts, health, jobs, projects, scenes
from apps.api.security.secrets import assert_runtime_secrets
from fastapi import FastAPI

__all__ = ["app", "reset_rate_limiter_state"]


@asynccontextmanager
async def _app_lifespan(_app: FastAPI) -> AsyncIterator[None]:
    assert_runtime_secrets()
    env_name = os.getenv("AIIC_ENV", "development").strip().lower()
    api_logger.info("runtime_security_validated env=%s", env_name)
    yield


app = FastAPI(title="AI Image Composer API", version="0.1.0", lifespan=_app_lifespan)
app.middleware("http")(enforce_rate_limit)
for module in (health, projects, scenes, jobs, artifacts):
    app.include_router(module.router)
