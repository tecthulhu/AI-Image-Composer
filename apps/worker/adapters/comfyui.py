"""ComfyUI backend: builds an API-format workflow from core nodes, queues it, waits.

Protocol (ComfyUI server API):
  POST /upload/image   multipart upload of init/control images (input folder)
  POST /prompt         {"prompt": <workflow>, "client_id": ...} -> {"prompt_id": ...}
  GET  /history/{id}   {} until finished, then outputs + status
  GET  /view?...       image bytes for an output entry
  POST /queue          {"delete": [id]} to drop a prompt we gave up on

Only core nodes are used, so a stock ComfyUI install with one checkpoint works.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from dataclasses import dataclass
from io import BytesIO
from urllib.parse import urlencode

from apps.worker.adapters.base import GeneratedImage, GenerationRequest
from apps.worker.adapters.http import http_json, http_request, validate_base_url
from apps.worker.imaging import open_image
from apps.worker.job_queue import RetryableJobError
from PIL import Image

SERVICE = "ComfyUI"
DEFAULT_SAMPLER = "euler_ancestral"
DEFAULT_SCHEDULER = "normal"
# Nodes whose output images are the result (and the optional foreground mask).
OUTPUT_NODE = "out"
MASK_OUTPUT_NODE = "out_mask"


@dataclass(frozen=True)
class ComfyUISettings:
    base_url: str
    checkpoint: str
    controlnet: str | None = None
    # Background-removal model (e.g. BiRefNet) in models/background_removal, used for
    # object cutouts via the core RemoveBackground node. None = heuristic cutout.
    bg_removal_model: str | None = None
    # Invert control images: wireframes are dark lines on white, while scribble/lineart
    # ControlNets expect light lines on black.
    invert_control: bool = True
    scheduler: str = DEFAULT_SCHEDULER
    timeout_seconds: float = 600.0
    request_timeout_seconds: float = 30.0
    poll_interval_seconds: float = 0.5

    @classmethod
    def from_env(cls) -> ComfyUISettings:
        base_url = os.getenv("COMFYUI_BASE_URL", "").strip()
        checkpoint = os.getenv("COMFYUI_CHECKPOINT", "").strip()
        if not base_url:
            raise ValueError("COMFYUI_BASE_URL is not set")
        if not checkpoint:
            raise ValueError(
                "COMFYUI_CHECKPOINT is not set (a checkpoint file name as listed in "
                "ComfyUI's models/checkpoints, e.g. sd_xl_base_1.0.safetensors)"
            )
        return cls(
            base_url=validate_base_url(base_url, setting="COMFYUI_BASE_URL"),
            checkpoint=checkpoint,
            controlnet=os.getenv("COMFYUI_CONTROLNET", "").strip() or None,
            bg_removal_model=os.getenv("COMFYUI_BG_REMOVAL_MODEL", "").strip() or None,
            invert_control=os.getenv("COMFYUI_CONTROLNET_INVERT", "true").lower()
            not in {"0", "false", "no"},
            scheduler=os.getenv("COMFYUI_SCHEDULER", DEFAULT_SCHEDULER).strip()
            or DEFAULT_SCHEDULER,
            timeout_seconds=float(os.getenv("COMFYUI_TIMEOUT_SECONDS", "600")),
        )


def build_workflow(
    request: GenerationRequest,
    settings: ComfyUISettings,
    *,
    init_image_name: str | None = None,
    control_image_name: str | None = None,
) -> dict[str, dict[str, object]]:
    """Return an API-format ComfyUI workflow for ``request``.

    ``*_image_name`` are names returned by /upload/image for the request's init and
    control images.
    """
    wf: dict[str, dict[str, object]] = {
        "ckpt": {
            "class_type": "CheckpointLoaderSimple",
            "inputs": {"ckpt_name": settings.checkpoint},
        },
        "pos": {
            "class_type": "CLIPTextEncode",
            "inputs": {"text": request.prompt, "clip": ["ckpt", 1]},
        },
        "neg": {
            "class_type": "CLIPTextEncode",
            "inputs": {"text": request.negative_prompt, "clip": ["ckpt", 1]},
        },
    }
    positive: list[object] = ["pos", 0]
    negative: list[object] = ["neg", 0]

    if request.control_image is not None and control_image_name and settings.controlnet:
        wf["ctl_img"] = {"class_type": "LoadImage", "inputs": {"image": control_image_name}}
        hint: list[object] = ["ctl_img", 0]
        if settings.invert_control:
            wf["ctl_inv"] = {"class_type": "ImageInvert", "inputs": {"image": hint}}
            hint = ["ctl_inv", 0]
        wf["ctl"] = {
            "class_type": "ControlNetLoader",
            "inputs": {"control_net_name": settings.controlnet},
        }
        wf["ctl_apply"] = {
            "class_type": "ControlNetApplyAdvanced",
            "inputs": {
                "positive": positive,
                "negative": negative,
                "control_net": ["ctl", 0],
                "image": hint,
                "strength": request.control_image.strength,
                "start_percent": 0.0,
                "end_percent": 1.0,
            },
        }
        positive, negative = ["ctl_apply", 0], ["ctl_apply", 1]

    denoise = 1.0
    if request.init_image is not None and init_image_name:
        wf["init_img"] = {"class_type": "LoadImage", "inputs": {"image": init_image_name}}
        wf["init_scaled"] = {
            "class_type": "ImageScale",
            "inputs": {
                "image": ["init_img", 0],
                "upscale_method": "lanczos",
                "width": request.width,
                "height": request.height,
                "crop": "disabled",
            },
        }
        wf["latent"] = {
            "class_type": "VAEEncode",
            "inputs": {"pixels": ["init_scaled", 0], "vae": ["ckpt", 2]},
        }
        denoise = request.init_image.strength
    else:
        wf["latent"] = {
            "class_type": "EmptyLatentImage",
            "inputs": {"width": request.width, "height": request.height, "batch_size": 1},
        }

    wf["sample"] = {
        "class_type": "KSampler",
        "inputs": {
            "model": ["ckpt", 0],
            "positive": positive,
            "negative": negative,
            "latent_image": ["latent", 0],
            "seed": request.seed,
            "steps": request.steps,
            "cfg": request.cfg_scale,
            "sampler_name": request.sampler or DEFAULT_SAMPLER,
            "scheduler": settings.scheduler,
            "denoise": denoise,
        },
    }
    wf["decode"] = {
        "class_type": "VAEDecode",
        "inputs": {"samples": ["sample", 0], "vae": ["ckpt", 2]},
    }
    # PreviewImage keeps results in ComfyUI's temp folder instead of its outputs.
    wf[OUTPUT_NODE] = {"class_type": "PreviewImage", "inputs": {"images": ["decode", 0]}}

    if request.want_mask and settings.bg_removal_model:
        wf["bg_model"] = {
            "class_type": "LoadBackgroundRemovalModel",
            "inputs": {"bg_removal_name": settings.bg_removal_model},
        }
        # RemoveBackground's MASK is 1.0 on the subject, 0.0 on the background.
        wf["bg_mask"] = {
            "class_type": "RemoveBackground",
            "inputs": {"bg_removal_model": ["bg_model", 0], "image": ["decode", 0]},
        }
        wf["bg_mask_img"] = {"class_type": "MaskToImage", "inputs": {"mask": ["bg_mask", 0]}}
        wf[MASK_OUTPUT_NODE] = {
            "class_type": "PreviewImage",
            "inputs": {"images": ["bg_mask_img", 0]},
        }
    return wf


def _multipart(fields: dict[str, str], file_field: str, filename: str, data: bytes):
    boundary = f"----aiic{uuid.uuid4().hex}"
    parts: list[bytes] = []
    for name, value in fields.items():
        parts.append(
            (
                f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'
            ).encode()
        )
    parts.append(
        (
            f'--{boundary}\r\nContent-Disposition: form-data; name="{file_field}"; '
            f'filename="{filename}"\r\nContent-Type: image/png\r\n\r\n'
        ).encode()
        + data
        + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


class ComfyUIBackend:
    name = "comfyui"

    def __init__(self, settings: ComfyUISettings) -> None:
        self.settings = settings
        self.client_id = f"aiic-{uuid.uuid4().hex[:12]}"

    @property
    def supports_controlnet(self) -> bool:
        return self.settings.controlnet is not None

    @classmethod
    def from_env(cls) -> ComfyUIBackend:
        return cls(ComfyUISettings.from_env())

    # -- HTTP -------------------------------------------------------------------------

    def _url(self, path: str) -> str:
        return f"{self.settings.base_url}{path}"

    def _upload(self, png_bytes: bytes) -> str:
        body, content_type = _multipart(
            {"type": "input", "overwrite": "true"},
            "image",
            f"aiic_{uuid.uuid4().hex}.png",
            png_bytes,
        )
        result = json.loads(
            http_request(
                self._url("/upload/image"),
                method="POST",
                body=body,
                headers={"Content-Type": content_type},
                timeout=self.settings.request_timeout_seconds,
                service=SERVICE,
            )
        )
        name = result.get("name")
        if not isinstance(name, str) or not name:
            raise RuntimeError(f"{SERVICE} upload returned no file name")
        subfolder = result.get("subfolder") or ""
        return f"{subfolder}/{name}" if subfolder else name

    def _queue(self, workflow: dict) -> str:
        try:
            result = http_json(
                self._url("/prompt"),
                payload={"prompt": workflow, "client_id": self.client_id},
                timeout=self.settings.request_timeout_seconds,
                service=SERVICE,
            )
        except RetryableJobError:
            raise  # server down/overloaded: let the queue retry
        except RuntimeError as exc:
            # 400 = workflow rejected (unknown checkpoint, bad sampler...): not retryable.
            raise RuntimeError(f"{SERVICE} rejected the workflow: {exc}") from exc
        prompt_id = result.get("prompt_id") if isinstance(result, dict) else None
        if not isinstance(prompt_id, str):
            raise RuntimeError(f"{SERVICE} did not return a prompt_id: {result!r}"[:500])
        node_errors = result.get("node_errors")
        if node_errors:
            raise RuntimeError(f"{SERVICE} node errors: {json.dumps(node_errors)[:1000]}")
        return prompt_id

    def _wait(self, prompt_id: str) -> dict:
        deadline = time.monotonic() + self.settings.timeout_seconds
        while True:
            history = http_json(
                self._url(f"/history/{prompt_id}"),
                timeout=self.settings.request_timeout_seconds,
                service=SERVICE,
            )
            entry = history.get(prompt_id) if isinstance(history, dict) else None
            if isinstance(entry, dict):
                status = entry.get("status") or {}
                if status.get("status_str") == "error":
                    raise RuntimeError(f"{SERVICE} execution failed: {_execution_error(status)}")
                if status.get("completed", True) and entry.get("outputs"):
                    return entry
            if time.monotonic() >= deadline:
                self._forget(prompt_id)
                raise RetryableJobError(
                    f"{SERVICE} did not finish within {self.settings.timeout_seconds:.0f}s"
                )
            time.sleep(self.settings.poll_interval_seconds)

    def _forget(self, prompt_id: str) -> None:
        try:
            http_json(
                self._url("/queue"),
                payload={"delete": [prompt_id]},
                timeout=self.settings.request_timeout_seconds,
                service=SERVICE,
            )
        except Exception:  # noqa: BLE001 - best effort cleanup
            return

    def _fetch_output(self, entry: dict, node: str = OUTPUT_NODE) -> Image.Image:
        images = (entry.get("outputs", {}).get(node) or {}).get("images") or []
        if not images:
            raise RuntimeError(f"{SERVICE} finished without an output image")
        ref = images[0]
        query = urlencode(
            {
                "filename": ref.get("filename", ""),
                "subfolder": ref.get("subfolder", ""),
                "type": ref.get("type", "temp"),
            }
        )
        data = http_request(
            self._url(f"/view?{query}"),
            timeout=self.settings.request_timeout_seconds,
            service=SERVICE,
        )
        try:
            with open_image(BytesIO(data)) as output:
                return output.convert("RGB")
        except Exception as exc:
            raise RuntimeError(f"{SERVICE} returned an unreadable image: {exc}") from exc

    # -- ImageBackend ---------------------------------------------------------------------

    def generate(self, request: GenerationRequest) -> GeneratedImage:
        init_name = self._upload(request.init_image.png_bytes) if request.init_image else None
        use_control = request.control_image is not None and self.settings.controlnet is not None
        control_name = self._upload(request.control_image.png_bytes) if use_control else None
        workflow = build_workflow(
            request, self.settings, init_image_name=init_name, control_image_name=control_name
        )
        prompt_id = self._queue(workflow)
        entry = self._wait(prompt_id)
        image = self._fetch_output(entry)
        mask = None
        if MASK_OUTPUT_NODE in workflow:
            mask = self._fetch_output(entry, MASK_OUTPUT_NODE).convert("L")
        mode = "img2img" if init_name else "txt2img"
        return GeneratedImage(
            image=image,
            seed=request.seed,
            mask=mask,
            details={
                "backend": self.name,
                "checkpoint": self.settings.checkpoint,
                "mode": f"{mode}+controlnet" if control_name else mode,
                "sampler": request.sampler or DEFAULT_SAMPLER,
                "scheduler": self.settings.scheduler,
                "prompt_id": prompt_id,
                **({"cutout": self.settings.bg_removal_model} if mask is not None else {}),
            },
        )


def _execution_error(status: dict) -> str:
    for message in status.get("messages") or []:
        if isinstance(message, list) and len(message) == 2 and message[0] == "execution_error":
            data = message[1] if isinstance(message[1], dict) else {}
            return f"{data.get('node_type', '?')}: {data.get('exception_message', '')}".strip()[
                :1000
            ]
    return "unknown error"
