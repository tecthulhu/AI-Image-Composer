from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from PIL import Image


@dataclass(frozen=True)
class ConditioningImage:
    """An image that guides generation: used as img2img init or as a ControlNet hint."""

    png_bytes: bytes
    # img2img: how much to change the init image (0 = keep, 1 = ignore).
    # ControlNet: how strongly the hint constrains the result.
    strength: float


@dataclass(frozen=True)
class GenerationRequest:
    prompt: str
    negative_prompt: str
    width: int
    height: int
    seed: int
    steps: int
    cfg_scale: float
    # Backend-specific sampler name, or None for the backend's default.
    sampler: str | None = None
    init_image: ConditioningImage | None = None
    control_image: ConditioningImage | None = None
    # Ask the backend for a foreground mask too (object cutouts), if it can make one.
    want_mask: bool = False


@dataclass(frozen=True)
class AdapterResult:
    """What a job renderer hands back to the worker for persistence."""

    png_bytes: bytes
    width: int
    height: int
    subtype: str
    adapter_name: str
    mask_png_bytes: bytes | None = None
    mask_subtype: str | None = None
    # Stored with the artifact: seed, settings, backend details (for reproducibility).
    metadata: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class GeneratedImage:
    image: Image.Image
    seed: int
    # Foreground mask ("L": 255 = subject), when requested and supported.
    mask: Image.Image | None = None
    # Backend facts worth recording with the artifact (model, sampler, mode, ...).
    details: dict[str, object] = field(default_factory=dict)


class ImageBackend(Protocol):
    name: str
    # Whether ``control_image`` is honoured; renderers fall back to img2img otherwise.
    supports_controlnet: bool

    def generate(self, request: GenerationRequest) -> GeneratedImage: ...
