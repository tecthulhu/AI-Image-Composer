"""Which renderer handles a generation job, and with which image backend.

Configuration (environment):

  AIIC_IMAGE_BACKEND                  auto (default) | comfyui | a1111 | fake
  AIIC_IMAGE_BACKEND_SKETCH           per-job-type override (same values)
  AIIC_IMAGE_BACKEND_OBJECT_RENDER    per-job-type override (same values)

``auto`` picks ComfyUI if COMFYUI_BASE_URL is set, else SD WebUI if A1111_BASE_URL
is set, else the fake placeholder adapters. The legacy SKETCH_ADAPTER_MODE /
OBJECT_RENDER_ADAPTER_MODE variables are still honoured ("real" means A1111).
Backends are created once per process and reused across jobs.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable
from typing import Protocol

from apps.worker.adapters.a1111 import SdWebUiBackend, SdWebUiClient
from apps.worker.adapters.base import AdapterResult, ImageBackend
from apps.worker.adapters.comfyui import ComfyUIBackend
from apps.worker.adapters.http import MAX_ERROR_DETAIL_BYTES
from apps.worker.adapters.renderers import ArtifactLoader, ObjectRenderer, SketchRenderer
from apps.worker.fake_adapters import render_placeholder_png

__all__ = [
    "MAX_ERROR_DETAIL_BYTES",
    "AdapterResult",
    "GenerationAdapter",
    "SdWebUiClient",
    "reset_backend_cache",
    "resolve_adapter",
    "resolve_backend_name",
]

BACKEND_FACTORIES: dict[str, Callable[[], ImageBackend]] = {
    "comfyui": ComfyUIBackend.from_env,
    "a1111": SdWebUiBackend.from_env,
}
SUPPORTED_JOB_TYPES = ("SKETCH", "OBJECT_RENDER")
_LEGACY_MODE_ENV = {
    "SKETCH": "SKETCH_ADAPTER_MODE",
    "OBJECT_RENDER": "OBJECT_RENDER_ADAPTER_MODE",
}
_LEGACY_REAL = {"real", "sd_webui", "true", "1", "yes"}

_backends: dict[str, ImageBackend] = {}
_backends_lock = threading.Lock()


class GenerationAdapter(Protocol):
    def render(
        self,
        *,
        scene_id: str,
        job_id: str,
        input_payload: dict[str, object],
        load_artifact: ArtifactLoader | None = None,
    ) -> AdapterResult: ...


class _FakeAdapter:
    """Instant placeholder output, used when no image backend is configured."""

    def __init__(self, job_type: str, name: str) -> None:
        self.job_type = job_type
        self.name = name

    def render(
        self,
        *,
        scene_id: str,
        job_id: str,
        input_payload: dict[str, object],
        load_artifact: ArtifactLoader | None = None,
    ) -> AdapterResult:
        rendered = render_placeholder_png(job_type=self.job_type, scene_id=scene_id, job_id=job_id)
        return AdapterResult(
            png_bytes=rendered.png_bytes,
            width=rendered.width,
            height=rendered.height,
            subtype=rendered.subtype,
            adapter_name=self.name,
        )


_FAKES = {
    "SKETCH": _FakeAdapter("SKETCH", "fake_sketch_v1"),
    "OBJECT_RENDER": _FakeAdapter("OBJECT_RENDER", "fake_object_v1"),
}


def _auto_backend() -> str:
    if os.getenv("COMFYUI_BASE_URL", "").strip():
        return "comfyui"
    if os.getenv("A1111_BASE_URL", "").strip():
        return "a1111"
    return "fake"


def resolve_backend_name(job_type: str) -> str:
    choice = os.getenv(f"AIIC_IMAGE_BACKEND_{job_type}", "").strip().lower()
    if not choice:
        legacy = os.getenv(_LEGACY_MODE_ENV.get(job_type, ""), "auto").strip().lower()
        if legacy in _LEGACY_REAL:
            choice = "a1111"
        elif legacy not in {"", "auto"}:
            choice = "fake"
    if not choice:
        choice = os.getenv("AIIC_IMAGE_BACKEND", "auto").strip().lower() or "auto"
    if choice == "auto":
        choice = _auto_backend()
    if choice != "fake" and choice not in BACKEND_FACTORIES:
        raise ValueError(
            f"Unknown image backend '{choice}' for {job_type} "
            f"(expected one of: auto, fake, {', '.join(sorted(BACKEND_FACTORIES))})"
        )
    return choice


def _backend(name: str) -> ImageBackend:
    with _backends_lock:
        if name not in _backends:
            _backends[name] = BACKEND_FACTORIES[name]()
        return _backends[name]


def reset_backend_cache() -> None:
    """Drop cached backends (tests, or after changing configuration)."""
    with _backends_lock:
        _backends.clear()


def resolve_adapter(job_type: str) -> GenerationAdapter:
    if job_type not in SUPPORTED_JOB_TYPES:
        raise ValueError(f"No adapter configured for job type '{job_type}'")
    name = resolve_backend_name(job_type)
    if name == "fake":
        return _FAKES[job_type]
    backend = _backend(name)
    return SketchRenderer(backend) if job_type == "SKETCH" else ObjectRenderer(backend)
