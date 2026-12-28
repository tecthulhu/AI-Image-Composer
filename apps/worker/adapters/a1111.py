"""Automatic1111-compatible SD WebUI backend (/sdapi/v1/txt2img and /img2img)."""

from __future__ import annotations

import base64
import os
from io import BytesIO

from apps.worker.adapters.base import GeneratedImage, GenerationRequest
from apps.worker.adapters.http import http_json, validate_base_url
from apps.worker.imaging import open_image
from PIL import Image

SERVICE = "SD WebUI"
DEFAULT_SAMPLER = "Euler a"


class SdWebUiClient:
    def __init__(self, base_url: str, *, timeout_seconds: float = 300.0) -> None:
        self.base_url = validate_base_url(base_url, setting="A1111_BASE_URL")
        self.timeout_seconds = timeout_seconds

    def call(self, endpoint: str, payload: dict[str, object]) -> Image.Image:
        decoded = http_json(
            f"{self.base_url}/sdapi/v1/{endpoint}",
            payload=payload,
            timeout=self.timeout_seconds,
            service=SERVICE,
        )
        images = decoded.get("images") if isinstance(decoded, dict) else None
        if not isinstance(images, list) or not images:
            raise RuntimeError(f"{SERVICE} did not return image outputs")
        encoded = images[0]
        if not isinstance(encoded, str) or not encoded:
            raise RuntimeError(f"{SERVICE} output image payload invalid")
        try:
            image_bytes = base64.b64decode(encoded.split(",", 1)[-1])
            with open_image(BytesIO(image_bytes)) as output:
                return output.convert("RGB")
        except Exception as exc:
            raise RuntimeError(f"{SERVICE} returned an unreadable image: {exc}") from exc

    def txt2img(
        self,
        *,
        prompt: str,
        negative_prompt: str,
        width: int,
        height: int,
        steps: int,
        cfg_scale: float,
    ) -> Image.Image:
        """Kept for callers of the original client API."""
        return self.call(
            "txt2img",
            {
                "prompt": prompt,
                "negative_prompt": negative_prompt,
                "width": width,
                "height": height,
                "steps": steps,
                "cfg_scale": cfg_scale,
                "sampler_name": DEFAULT_SAMPLER,
                "batch_size": 1,
                "n_iter": 1,
            },
        )


class SdWebUiBackend:
    name = "a1111"
    supports_controlnet = False  # needs the sd-webui-controlnet extension; not wired up

    def __init__(self, client: SdWebUiClient) -> None:
        self.client = client

    @classmethod
    def from_env(cls) -> SdWebUiBackend:
        base_url = os.getenv("A1111_BASE_URL", "").strip()
        if not base_url:
            raise ValueError("A1111_BASE_URL is not set")
        return cls(SdWebUiClient(base_url))

    def generate(self, request: GenerationRequest) -> GeneratedImage:
        payload: dict[str, object] = {
            "prompt": request.prompt,
            "negative_prompt": request.negative_prompt,
            "width": request.width,
            "height": request.height,
            "steps": request.steps,
            "cfg_scale": request.cfg_scale,
            "seed": request.seed,
            "sampler_name": request.sampler or DEFAULT_SAMPLER,
            "batch_size": 1,
            "n_iter": 1,
        }
        endpoint = "txt2img"
        if request.init_image is not None:
            endpoint = "img2img"
            payload["init_images"] = [base64.b64encode(request.init_image.png_bytes).decode()]
            payload["denoising_strength"] = request.init_image.strength
            payload["resize_mode"] = 0  # just resize
        image = self.client.call(endpoint, payload)
        return GeneratedImage(
            image=image,
            seed=request.seed,
            details={
                "backend": self.name,
                "mode": endpoint,
                "sampler": request.sampler or DEFAULT_SAMPLER,
            },
        )
