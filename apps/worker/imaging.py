"""Pure image and geometry operations used by the compositing handlers."""

import math
from io import BytesIO

from apps.api.models.scenespec import MAX_OBJECT_SIDE
from apps.worker.jobdata import to_float, to_int
from PIL import Image, ImageFilter

# Formats the worker ever needs to decode: its own PNG artifacts and backend outputs.
# Restricting Pillow's format sniffing keeps less-used decoders (TIFF, etc.), a common
# source of Pillow advisories, off the path for uploaded or remote images.
DECODE_FORMATS = ("PNG", "JPEG", "WEBP")


def open_image(source):
    """Image.open limited to DECODE_FORMATS (raises for anything else)."""
    return Image.open(source, formats=list(DECODE_FORMATS))


PALETTE_TINTS: dict[str, tuple[int, int, int]] = {
    "balanced_warm": (226, 189, 152),
    "vibrant_pop": (230, 176, 214),
    "muted_cinematic": (168, 174, 189),
    "pastel_soft": (221, 206, 228),
    "nocturne_cool": (132, 162, 208),
}


LIGHTING_TINTS: dict[str, tuple[int, int, int]] = {
    "soft_indoor": (245, 218, 188),
    "golden_hour": (255, 198, 142),
    "studio_even": (226, 232, 239),
    "night_neon": (153, 176, 255),
}


def image_to_png_bytes(image: Image.Image) -> bytes:
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def object_render_size(object_payload: dict[str, object]) -> tuple[int, int]:
    """Rendered (scaled) size of an object in canvas pixels, bounded."""
    width = to_float(object_payload.get("width"), 120) * to_float(object_payload.get("scale_x"), 1)
    height = to_float(object_payload.get("height"), 84) * to_float(object_payload.get("scale_y"), 1)
    return (
        min(MAX_OBJECT_SIDE, max(1, int(round(width)))),
        min(MAX_OBJECT_SIDE, max(1, int(round(height)))),
    )


def object_footprint(object_payload: dict[str, object]) -> tuple[int, int, int, int]:
    """Canvas-space bounding box (x, y, w, h) of an object as rendered: scaled, then
    rotated about its center. Used both to place objects and to pick zone members."""
    width, height = object_render_size(object_payload)
    center_x = to_float(object_payload.get("x"), 0) + width / 2
    center_y = to_float(object_payload.get("y"), 0) + height / 2
    theta = math.radians(to_float(object_payload.get("rotation_deg"), 0))
    box_w = abs(width * math.cos(theta)) + abs(height * math.sin(theta))
    box_h = abs(width * math.sin(theta)) + abs(height * math.cos(theta))
    eps = 1e-6  # cos(90deg) is ~6e-17, not 0: don't let float noise round a side up
    return (
        int(math.floor(center_x - box_w / 2 + eps)),
        int(math.floor(center_y - box_h / 2 + eps)),
        max(1, int(math.ceil(box_w - eps))),
        max(1, int(math.ceil(box_h - eps))),
    )


def composite_at(canvas: Image.Image, image: Image.Image, x: int, y: int) -> None:
    """Alpha-composite ``image`` over ``canvas`` at (x, y), clipped to the canvas.

    Uses the Porter-Duff "over" operator. ``Image.paste(img, pos, img)`` (used before)
    blends the alpha channel linearly, darkening semi-transparent edges and halving
    alpha on transparent backgrounds.
    """
    left, top = max(0, -x), max(0, -y)
    right = min(image.width, canvas.width - x)
    bottom = min(image.height, canvas.height - y)
    if right <= left or bottom <= top:
        return
    canvas.alpha_composite(image, dest=(x + left, y + top), source=(left, top, right, bottom))


def place_object(
    canvas: Image.Image,
    rgba_image: Image.Image,
    object_payload: dict[str, object],
    origin: tuple[int, int] = (0, 0),
) -> None:
    """Scale, rotate and composite an object's artifact onto ``canvas``, whose top-left
    sits at ``origin`` in scene coordinates (non-zero for zone canvases)."""
    width, height = object_render_size(object_payload)
    resized = rgba_image.resize((width, height), Image.Resampling.BICUBIC)
    rotation_deg = to_float(object_payload.get("rotation_deg"), 0)
    placed = (
        resized.rotate(-rotation_deg, expand=True, resample=Image.Resampling.BICUBIC)
        if rotation_deg
        else resized
    )
    center_x = to_float(object_payload.get("x"), 0) + width / 2
    center_y = to_float(object_payload.get("y"), 0) + height / 2
    composite_at(
        canvas,
        placed,
        int(round(center_x - placed.width / 2 - origin[0])),
        int(round(center_y - placed.height / 2 - origin[1])),
    )


def zone_bounds(
    zone_payload: dict[str, object], canvas_width: int, canvas_height: int
) -> tuple[int, int, int, int]:
    shape = zone_payload.get("shape")
    if not isinstance(shape, dict):
        return (0, 0, 1, 1)

    shape_type = shape.get("type")
    if shape_type == "lasso":
        points = shape.get("points")
        if isinstance(points, list):
            valid_points = [
                (to_float(point.get("x"), 0), to_float(point.get("y"), 0))
                for point in points
                if isinstance(point, dict)
            ]
            if len(valid_points) >= 3:
                xs = [point[0] for point in valid_points]
                ys = [point[1] for point in valid_points]
                min_x = int(max(0, min(xs)))
                min_y = int(max(0, min(ys)))
                max_x = int(min(canvas_width, max(xs)))
                max_y = int(min(canvas_height, max(ys)))
                return (
                    min_x,
                    min_y,
                    max(1, max_x - min_x),
                    max(1, max_y - min_y),
                )

    raw_x = to_int(shape.get("x"), 0)
    raw_y = to_int(shape.get("y"), 0)
    left = min(max(0, raw_x), max(0, canvas_width - 1))
    top = min(max(0, raw_y), max(0, canvas_height - 1))
    right = min(canvas_width, raw_x + max(1, to_int(shape.get("width"), 1)))
    bottom = min(canvas_height, raw_y + max(1, to_int(shape.get("height"), 1)))
    return (left, top, max(1, right - left), max(1, bottom - top))


def intersects(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return ax < bx + bw and ax + aw > bx and ay < by + bh and ay + ah > by


def infer_zone_object_ids(
    zone_bounds: tuple[int, int, int, int],
    ordered_objects: list[dict[str, object]],
) -> list[str]:
    included: list[str] = []
    for object_payload in ordered_objects:
        object_id = object_payload.get("id")
        if not isinstance(object_id, str):
            continue
        if intersects(zone_bounds, object_footprint(object_payload)):
            included.append(object_id)
    return included


def refine_image(
    source_image: Image.Image,
    *,
    strength: float,
    palette_preset: str,
    lighting_profile: str,
    harmonization_strength: float,
) -> Image.Image:
    """Seam-softening + palette/lighting harmonization pass (RGBA in, RGBA out)."""
    blur_radius = max(0.5, 2.4 * strength)
    # Blur premultiplied so transparent pixels' (black) color doesn't bleed into edges.
    softened = (
        source_image.convert("RGBa")
        .filter(ImageFilter.GaussianBlur(radius=blur_radius))
        .convert("RGBA")
    )
    blend_alpha = min(0.6, max(0.08, 0.55 * strength))
    blended = Image.blend(source_image, softened, blend_alpha)

    # Tint and sharpen color only. Blending with opaque overlays used to raise the
    # alpha of transparent areas, fogging them.
    alpha = blended.getchannel("A")
    colorized = blended.convert("RGB")
    palette_tint = PALETTE_TINTS.get(palette_preset)
    if palette_tint and harmonization_strength > 0:
        tint_overlay = Image.new("RGB", blended.size, palette_tint)
        tint_alpha = min(0.35, max(0.0, 0.08 + (0.2 * harmonization_strength)))
        colorized = Image.blend(colorized, tint_overlay, tint_alpha)

    lighting_tint = LIGHTING_TINTS.get(lighting_profile)
    if lighting_tint and harmonization_strength > 0:
        light_overlay = Image.new("RGB", blended.size, lighting_tint)
        light_alpha = min(0.2, max(0.0, 0.04 + (0.12 * harmonization_strength)))
        colorized = Image.blend(colorized, light_overlay, light_alpha)

    refined = colorized.filter(
        ImageFilter.UnsharpMask(radius=1.2, percent=max(40, int(60 + 90 * strength)), threshold=3)
    )
    refined.putalpha(alpha)
    return refined
