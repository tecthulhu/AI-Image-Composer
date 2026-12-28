"""Pixel-level checks for worker compositing, zone geometry and refinement."""

import pytest
from apps.worker import imaging, jobdata
from PIL import Image

HALF_ORANGE = (200, 100, 50, 128)


def _solid(color: tuple[int, int, int, int], size: tuple[int, int] = (10, 10)) -> Image.Image:
    return Image.new("RGBA", size, color)


def _close(actual: tuple[int, ...], expected: tuple[int, ...], tolerance: int = 2) -> bool:
    return all(abs(a - e) <= tolerance for a, e in zip(actual, expected, strict=True))


def test_composite_over_transparent_keeps_color_and_alpha() -> None:
    canvas = _solid((0, 0, 0, 0))

    imaging.composite_at(canvas, _solid(HALF_ORANGE), 0, 0)

    # Image.paste(img, pos, img) produced (100, 50, 25, 64): darkened, alpha halved.
    assert _close(canvas.getpixel((5, 5)), HALF_ORANGE)


def test_composite_over_opaque_uses_porter_duff_over() -> None:
    canvas = _solid((0, 0, 255, 255))

    imaging.composite_at(canvas, _solid(HALF_ORANGE), 0, 0)

    # out = src * a + dst * (1 - a), a = 128/255; alpha stays opaque (paste gave 191).
    assert _close(canvas.getpixel((5, 5)), (100, 50, 152, 255))


def test_composite_clips_at_every_edge() -> None:
    canvas = _solid((0, 0, 0, 0), (10, 10))
    opaque = (10, 20, 30, 255)

    imaging.composite_at(canvas, _solid(opaque, (6, 6)), -3, -3)  # top-left overhang
    imaging.composite_at(canvas, _solid(opaque, (6, 6)), 7, 7)  # bottom-right overhang
    imaging.composite_at(canvas, _solid(opaque, (6, 6)), 50, 50)  # fully outside

    assert canvas.getpixel((0, 0)) == opaque
    assert canvas.getpixel((2, 2)) == opaque
    assert canvas.getpixel((3, 3))[3] == 0
    assert canvas.getpixel((9, 9)) == opaque


def test_zone_canvas_composited_twice_matches_single_composite() -> None:
    direct = _solid((0, 0, 0, 0), (40, 40))
    via_zone = _solid((0, 0, 0, 0), (40, 40))
    payload = {"x": 10, "y": 10, "width": 10, "height": 10}

    imaging.place_object(direct, _solid(HALF_ORANGE), payload)
    zone = _solid((0, 0, 0, 0), (20, 20))
    imaging.place_object(zone, _solid(HALF_ORANGE), payload, origin=(5, 5))
    imaging.composite_at(via_zone, zone, 5, 5)

    # The zone path used to apply the alpha error twice: (25, 13, 6, 16).
    assert _close(via_zone.getpixel((15, 15)), direct.getpixel((15, 15)))
    assert _close(via_zone.getpixel((15, 15)), HALF_ORANGE)


def test_object_footprint_accounts_for_scale_and_rotation() -> None:
    scaled = {"x": 0, "y": 0, "width": 100, "height": 50, "scale_x": 3, "scale_y": 1}
    rotated = {"x": 0, "y": 0, "width": 100, "height": 20, "rotation_deg": 90}

    assert imaging.object_footprint(scaled) == (0, 0, 300, 50)
    # 100x20 rotated 90deg about its center (50, 10) becomes 20 wide, 100 tall.
    assert imaging.object_footprint(rotated) == (40, -40, 20, 100)


def test_zone_includes_object_whose_scaled_pixels_reach_it() -> None:
    zone_bounds = (250, 0, 50, 50)
    scaled = {"id": "obj", "x": 0, "y": 0, "width": 100, "height": 50, "scale_x": 3}

    # Unscaled width (100) never reaches x=250; the rendered width (300) does.
    assert imaging.infer_zone_object_ids(zone_bounds, [scaled]) == ["obj"]


@pytest.mark.parametrize(
    ("shape", "expected"),
    [
        ({"x": -50, "y": 10, "width": 100, "height": 20}, (0, 10, 50, 20)),
        ({"x": 90, "y": 90, "width": 50, "height": 50}, (90, 90, 10, 10)),
        ({"x": 10, "y": 10, "width": 5, "height": 5}, (10, 10, 5, 5)),
    ],
)
def test_zone_bounds_clip_to_canvas(shape: dict, expected: tuple[int, int, int, int]) -> None:
    assert imaging.zone_bounds({"shape": shape}, 100, 100) == expected


def test_canvas_size_is_clamped() -> None:
    spec = {"settings": {"canvas": {"width": 60000, "height": 60000}}}

    assert jobdata.resolve_canvas_size(spec) == (
        jobdata.MAX_CANVAS_SIDE,
        jobdata.MAX_CANVAS_SIDE,
    )


def test_refine_preserves_transparency() -> None:
    source = _solid((0, 0, 0, 0), (64, 64))
    source.paste(_solid((220, 40, 40, 255), (24, 24)), (20, 20))

    refined = imaging.refine_image(
        source,
        strength=0.6,
        palette_preset="balanced_warm",
        lighting_profile="golden_hour",
        harmonization_strength=0.8,
    )

    # Opaque tint overlays used to turn transparent pixels into (45, 37, 30, 51).
    assert refined.getpixel((2, 2))[3] == 0
    assert refined.getpixel((32, 32))[3] == 255
    # Premultiplied blur: the edge must not darken toward the transparent background.
    edge_r = refined.getpixel((20, 32))[0]
    assert edge_r > 150


def _encoded(fmt: str, mode: str = "RGB") -> bytes:
    import io

    out = io.BytesIO()
    Image.new(mode, (4, 4)).save(out, format=fmt)
    return out.getvalue()


@pytest.mark.parametrize("fmt", ["PNG", "JPEG", "WEBP"])
def test_open_image_accepts_expected_formats(fmt: str) -> None:
    import io

    with imaging.open_image(io.BytesIO(_encoded(fmt))) as image:
        assert image.size == (4, 4)


@pytest.mark.parametrize("fmt", ["TIFF", "BMP", "GIF"])
def test_open_image_refuses_other_formats(fmt: str) -> None:
    import io

    from PIL import UnidentifiedImageError

    with pytest.raises(UnidentifiedImageError):
        imaging.open_image(io.BytesIO(_encoded(fmt, "I" if fmt == "TIFF" else "RGB")))
