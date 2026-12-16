"""Backend-agnostic job renderers: SKETCH -> wireframe, OBJECT_RENDER -> RGBA cutout.

They turn a job's input (compiled prompt, scene settings, target object, selected
wireframe) into a GenerationRequest for any ImageBackend, then post-process the
result. Every artifact records the seed and settings needed to reproduce it.
"""

from __future__ import annotations

import math
import os
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from io import BytesIO

from apps.worker.adapters.base import (
    AdapterResult,
    ConditioningImage,
    GenerationRequest,
    ImageBackend,
)
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps

ArtifactLoader = Callable[[str], bytes | None]

MAX_SEED = 2**32 - 1
SKETCH_STYLE = (
    "single isolated object, centered, clean line art sketch, monochrome, simple outlines, "
    "plain white background, no scenery"
)
OBJECT_STYLE = "isolated subject, centered, full view, plain white background, studio lighting"
OBJECT_NEGATIVE = "busy background, scenery, cropped, cut off, text, watermark"
SKETCH_NEGATIVE = "room, interior, walls, windows, floor, scenery, shading, color, text"


@dataclass(frozen=True)
class RenderSettings:
    # Generation happens at roughly base_resolution^2 pixels in the target's aspect.
    # 1024 suits SDXL-class checkpoints; use 512 for SD 1.5.
    base_resolution: int = 1024
    # Without ControlNet, using the wireframe as an img2img init is opt-in: tested on
    # SDXL, line-art inits pull renders toward the black-on-white sketch look at any
    # useful denoise (0.75-0.95), so by default the wireframe is not used there.
    wireframe_img2img: bool = False
    # img2img denoise when the fallback is enabled.
    wireframe_denoise: float = 0.9
    # ControlNet strength when a wireframe is used as a control hint.
    # Tested with SDXL + xinsir scribble ControlNet: structure (pose, layout, parts)
    # holds from 0.45 up; higher values wash out colour and shading toward line art.
    wireframe_control_strength: float = 0.6

    @classmethod
    def from_env(cls) -> RenderSettings:
        def num(name: str, default: float, lo: float, hi: float) -> float:
            try:
                return min(hi, max(lo, float(os.getenv(name, str(default)))))
            except ValueError:
                return default

        return cls(
            wireframe_img2img=os.getenv("AIIC_WIREFRAME_IMG2IMG", "false").strip().lower()
            in {"1", "true", "yes"},
            base_resolution=int(num("AIIC_GEN_BASE_RESOLUTION", 1024, 256, 2048)),
            wireframe_denoise=num("AIIC_WIREFRAME_DENOISE", 0.9, 0.05, 1.0),
            wireframe_control_strength=num("AIIC_WIREFRAME_CONTROL_STRENGTH", 0.6, 0.0, 2.0),
        )


# -- request building -----------------------------------------------------------------


def _dict(value: object) -> dict[str, object]:
    return value if isinstance(value, dict) else {}


def _num(value: object, default: float) -> float:
    return (
        float(value) if isinstance(value, int | float) and not isinstance(value, bool) else default
    )


def prompt_from_payload(payload: dict[str, object]) -> tuple[str, str]:
    metadata = _dict(payload.get("metadata"))
    compiled = metadata.get("compiled_prompt")
    if isinstance(compiled, str) and compiled.strip():
        negative = metadata.get("compiled_negative_prompt")
        return compiled.strip(), negative.strip() if isinstance(negative, str) else ""
    prompt = payload.get("prompt")
    negative = payload.get("negative_prompt")
    return (
        prompt.strip() if isinstance(prompt, str) and prompt.strip() else "detailed subject",
        negative.strip() if isinstance(negative, str) else "",
    )


def target_aspect(payload: dict[str, object]) -> tuple[float, float]:
    """Width/height to generate for: the target object's rendered box, else the canvas."""
    spec = _dict(payload.get("scene_spec"))
    target_id = payload.get("target_object_id")
    for obj in spec.get("objects") or []:
        if isinstance(obj, dict) and obj.get("id") == target_id:
            t = _dict(obj.get("transform"))
            w = _num(t.get("width"), 120) * _num(t.get("scale_x"), 1)
            h = _num(t.get("height"), 84) * _num(t.get("scale_y"), 1)
            if w > 0 and h > 0:
                return w, h
    canvas = _dict(_dict(spec.get("settings")).get("canvas"))
    return _num(canvas.get("width"), 1024), _num(canvas.get("height"), 1024)


def generation_size(aspect_w: float, aspect_h: float, base_resolution: int) -> tuple[int, int]:
    """Size with ~base_resolution^2 pixels in the given aspect, in multiples of 64."""
    ratio = min(4.0, max(0.25, aspect_w / aspect_h if aspect_h > 0 else 1.0))
    area = base_resolution * base_resolution
    width = math.sqrt(area * ratio)
    height = area / width

    def snap(value: float) -> int:
        return int(min(2048, max(256, round(value / 64) * 64)))

    return snap(width), snap(height)


def resolve_seed(payload: dict[str, object]) -> int:
    """Explicit job seed, else a scene ``fixed:<n>`` seed policy, else random."""
    seed = payload.get("seed")
    if isinstance(seed, int) and not isinstance(seed, bool) and 0 <= seed <= MAX_SEED:
        return seed
    defaults = _dict(_dict(_dict(payload.get("scene_spec")).get("settings")).get("defaults"))
    policy = defaults.get("seed_policy")
    if isinstance(policy, str) and policy.startswith("fixed:"):
        try:
            return int(policy.split(":", 1)[1]) % (MAX_SEED + 1)
        except ValueError:
            pass
    return secrets.randbelow(MAX_SEED + 1)


def _with_style(style: str, prompt: str) -> str:
    return f"{style}, {prompt}" if prompt else style


def build_request(
    job_type: str,
    payload: dict[str, object],
    *,
    backend: ImageBackend,
    settings: RenderSettings,
    load_artifact: ArtifactLoader | None,
) -> tuple[GenerationRequest, dict[str, object]]:
    """Return the request plus metadata describing how it was derived."""
    prompt, negative = prompt_from_payload(payload)
    defaults = _dict(_dict(_dict(payload.get("scene_spec")).get("settings")).get("defaults"))
    sampler = defaults.get("sampler")
    width, height = generation_size(*target_aspect(payload), settings.base_resolution)

    if job_type == "SKETCH":
        prompt = _with_style(SKETCH_STYLE, prompt)
        if payload.get("target_object_id"):
            negative = ", ".join(part for part in (negative, SKETCH_NEGATIVE) if part)
    else:
        prompt = _with_style(OBJECT_STYLE, prompt)
        negative = ", ".join(part for part in (negative, OBJECT_NEGATIVE) if part)

    init_image = control_image = None
    conditioning: dict[str, object] = {}
    wireframe_id = payload.get("wireframe_artifact_id")
    if job_type == "OBJECT_RENDER" and isinstance(wireframe_id, str) and load_artifact:
        wireframe = load_artifact(wireframe_id)
        if wireframe:
            if backend.supports_controlnet:
                control_image = ConditioningImage(wireframe, settings.wireframe_control_strength)
                conditioning = {"mode": "controlnet", "strength": control_image.strength}
            elif settings.wireframe_img2img:
                init_image = ConditioningImage(wireframe, settings.wireframe_denoise)
                conditioning = {"mode": "img2img", "denoise": init_image.strength}
            else:
                conditioning = {"mode": "none", "reason": "no ControlNet configured"}
            conditioning["wireframe_artifact_id"] = wireframe_id

    request = GenerationRequest(
        prompt=prompt,
        negative_prompt=negative,
        width=width,
        height=height,
        seed=resolve_seed(payload),
        steps=int(min(150, max(1, _num(defaults.get("steps"), 30)))),
        cfg_scale=min(30.0, max(0.0, _num(defaults.get("cfg_scale"), 7.0))),
        sampler=sampler if isinstance(sampler, str) and sampler not in {"", "default"} else None,
        init_image=init_image,
        control_image=control_image,
        want_mask=job_type == "OBJECT_RENDER",
    )
    return request, {"conditioning": conditioning} if conditioning else {}


# -- post-processing ------------------------------------------------------------------


def _png(image: Image.Image) -> bytes:
    out = BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def to_wireframe(image: Image.Image) -> Image.Image:
    """Dark edge lines on white, RGBA."""
    edges = ImageOps.autocontrast(ImageOps.grayscale(image).filter(ImageFilter.FIND_EDGES))
    return ImageOps.colorize(edges, black="white", white="black").convert("RGBA")


def cutout_alpha(
    image: Image.Image, *, max_saturation: int = 40, max_edge: int = 14
) -> Image.Image:
    """Heuristic alpha mask: remove the plain backdrop connected to the image border.

    Fallback for backends without a background-removal model. "Plain white
    background" prompts give a white-to-grey studio backdrop, often vignetted, so a
    brightness threshold doesn't work. Background is grown from the border through
    pixels that are unsaturated (grey/white) and away from strong edges; areas
    inside the subject, even white ones, aren't reachable and stay opaque.
    """
    gray = ImageOps.grayscale(image)
    saturation = image.convert("HSV").getchannel("S")
    # Dilate edges so the fill can't leak through thin gaps in the subject outline.
    # Blur first: generated backdrops carry fine noise that would read as edges.
    smooth = gray.filter(ImageFilter.GaussianBlur(radius=1.5))
    edges = smooth.filter(ImageFilter.FIND_EDGES).filter(ImageFilter.MaxFilter(5))
    flat = edges.point(lambda v: 255 if v <= max_edge else 0)
    grey = saturation.point(lambda v: 255 if v <= max_saturation else 0)
    # 255 = candidate background (plain, unsaturated), 0 = subject.
    candidate = ImageChops.multiply(flat, grey)
    # PIL's kernel filters copy the outermost pixels unfiltered, so the edge map is
    # meaningless in a thin frame at the border (where the fill is seeded). Judge
    # that frame on greyness alone.
    frame = Image.new("L", image.size, 255)
    frame.paste(0, (3, 3, max(3, image.width - 3), max(3, image.height - 3)))
    candidate = ImageChops.lighter(candidate, ImageChops.multiply(grey, frame))
    # Drop isolated specks either way (noise dots in the backdrop, pinholes).
    candidate = candidate.filter(ImageFilter.MedianFilter(5))
    w, h = candidate.size
    border = [(x, 0) for x in range(w)] + [(x, h - 1) for x in range(w)]
    border += [(0, y) for y in range(h)] + [(w - 1, y) for y in range(h)]
    for point in border:
        if candidate.getpixel(point) == 255:
            ImageDraw.floodfill(candidate, point, 128)
    # Background (128) -> transparent; everything else opaque; soften the edge a bit.
    alpha = candidate.point(lambda v: 0 if v == 128 else 255)
    return alpha.filter(ImageFilter.GaussianBlur(radius=1.0))


# -- renderers ------------------------------------------------------------------------


class _Renderer:
    job_type: str = ""

    def __init__(self, backend: ImageBackend, settings: RenderSettings | None = None) -> None:
        self.backend = backend
        self.settings = settings or RenderSettings.from_env()

    def _generate(self, payload: dict[str, object], load_artifact: ArtifactLoader | None):
        request, derived = build_request(
            self.job_type,
            payload,
            backend=self.backend,
            settings=self.settings,
            load_artifact=load_artifact,
        )
        generated = self.backend.generate(request)
        metadata: dict[str, object] = {
            **generated.details,
            **derived,
            "seed": generated.seed,
            "steps": request.steps,
            "cfg_scale": request.cfg_scale,
            "width": request.width,
            "height": request.height,
            "prompt": request.prompt[:2000],
            "negative_prompt": request.negative_prompt[:2000],
        }
        return generated.image, metadata, generated.mask

    @property
    def adapter_name(self) -> str:
        return f"{self.backend.name}_{self.job_type.lower()}_v2"


class SketchRenderer(_Renderer):
    job_type = "SKETCH"

    def render(
        self,
        *,
        scene_id: str,
        job_id: str,
        input_payload: dict[str, object],
        load_artifact: ArtifactLoader | None = None,
    ) -> AdapterResult:
        image, metadata, _ = self._generate(input_payload, load_artifact)
        wire = to_wireframe(image)
        return AdapterResult(
            png_bytes=_png(wire),
            width=wire.width,
            height=wire.height,
            subtype="WIRE",
            adapter_name=self.adapter_name,
            metadata=metadata,
        )


class ObjectRenderer(_Renderer):
    job_type = "OBJECT_RENDER"

    def render(
        self,
        *,
        scene_id: str,
        job_id: str,
        input_payload: dict[str, object],
        load_artifact: ArtifactLoader | None = None,
    ) -> AdapterResult:
        image, metadata, mask = self._generate(input_payload, load_artifact)
        if mask is not None and mask.size == image.size:
            alpha = mask
        else:
            alpha = cutout_alpha(image)
            metadata["cutout"] = "heuristic"
        rgba = image.convert("RGBA")
        rgba.putalpha(alpha)
        return AdapterResult(
            png_bytes=_png(rgba),
            width=rgba.width,
            height=rgba.height,
            subtype="RENDER",
            adapter_name=self.adapter_name,
            mask_png_bytes=_png(alpha),
            mask_subtype="RMASK",
            metadata=metadata,
        )
