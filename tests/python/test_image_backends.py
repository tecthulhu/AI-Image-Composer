"""Image backends (ComfyUI, SD WebUI), renderers and backend selection."""

import io
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from apps.api.db import models as db_models
from apps.api.services.artifact_store import LocalArtifactStore
from apps.worker import model_adapters, worker
from apps.worker.adapters import http as backend_http
from apps.worker.adapters.a1111 import SdWebUiBackend, SdWebUiClient
from apps.worker.adapters.base import GeneratedImage, GenerationRequest
from apps.worker.adapters.comfyui import ComfyUIBackend, ComfyUISettings
from apps.worker.adapters.renderers import (
    ObjectRenderer,
    RenderSettings,
    SketchRenderer,
    build_request,
    cutout_alpha,
    generation_size,
    resolve_seed,
)
from apps.worker.job_queue import RetryableJobError
from PIL import Image, ImageDraw

SETTINGS = RenderSettings(
    base_resolution=1024,
    wireframe_img2img=True,
    wireframe_denoise=0.6,
    wireframe_control_strength=0.9,
)


def _png(image: Image.Image) -> bytes:
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def _subject_on_white(size=(64, 64)) -> Image.Image:
    """White background, dark square subject with a white 'shirt' patch inside it."""
    image = Image.new("RGB", size, (255, 255, 255))
    draw = ImageDraw.Draw(image)
    draw.rectangle((16, 16, 47, 47), fill=(30, 40, 60))
    draw.rectangle((26, 26, 37, 37), fill=(255, 255, 255))
    return image


def _payload(**extra) -> dict:
    return {
        "scene_spec": {
            "settings": {"defaults": {"steps": 25, "cfg_scale": 6.5, "sampler": "dpmpp_2m"}},
            "objects": [
                {
                    "id": "obj_1",
                    "transform": {"width": 200, "height": 100, "scale_x": 1, "scale_y": 1},
                }
            ],
        },
        "target_object_id": "obj_1",
        "metadata": {"compiled_prompt": "a red boat", "compiled_negative_prompt": "blurry"},
        **extra,
    }


class _Backend:
    """Records requests; returns a subject-on-white image at the requested size."""

    name = "test"

    def __init__(self, supports_controlnet=False):
        self.supports_controlnet = supports_controlnet
        self.requests: list[GenerationRequest] = []

    def generate(self, request):
        self.requests.append(request)
        image = _subject_on_white((request.width, request.height))
        return GeneratedImage(image=image, seed=request.seed, details={"backend": self.name})


# --- request building -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("aspect", "expected"),
    [((1, 1), (1024, 1024)), ((2, 1), (1472, 704)), ((1, 2), (704, 1472)), ((100, 1), (2048, 512))],
)
def test_generation_size_keeps_aspect_in_multiples_of_64(aspect, expected) -> None:
    width, height = generation_size(*aspect, base_resolution=1024)

    assert (width, height) == expected
    assert width % 64 == 0 and height % 64 == 0


def test_seed_resolution() -> None:
    assert resolve_seed({"seed": 42}) == 42
    fixed = {"scene_spec": {"settings": {"defaults": {"seed_policy": "fixed:777"}}}}
    assert resolve_seed(fixed) == 777
    random_seed = resolve_seed({})
    assert 0 <= random_seed < 2**32


def test_build_request_uses_scene_settings_and_target_aspect() -> None:
    request, derived = build_request(
        "OBJECT_RENDER", _payload(seed=9), backend=_Backend(), settings=SETTINGS, load_artifact=None
    )

    assert request.width > request.height  # 200x100 target
    assert (request.steps, request.cfg_scale, request.sampler, request.seed) == (
        25,
        6.5,
        "dpmpp_2m",
        9,
    )
    assert "a red boat" in request.prompt and "white background" in request.prompt
    assert "blurry" in request.negative_prompt
    assert request.init_image is None and request.control_image is None
    assert derived == {}


def test_wireframe_becomes_img2img_init_without_controlnet() -> None:
    wire = _png(Image.new("RGB", (8, 8), "white"))

    request, derived = build_request(
        "OBJECT_RENDER",
        _payload(wireframe_artifact_id="art_wire"),
        backend=_Backend(supports_controlnet=False),
        settings=SETTINGS,
        load_artifact=lambda artifact_id: wire if artifact_id == "art_wire" else None,
    )

    assert request.init_image is not None and request.init_image.strength == 0.6
    assert request.control_image is None
    assert derived["conditioning"]["mode"] == "img2img"


def test_wireframe_is_not_used_without_controlnet_by_default() -> None:
    wire = _png(Image.new("RGB", (8, 8), "white"))

    request, derived = build_request(
        "OBJECT_RENDER",
        _payload(wireframe_artifact_id="art_wire"),
        backend=_Backend(supports_controlnet=False),
        settings=RenderSettings(),
        load_artifact=lambda _id: wire,
    )

    assert request.init_image is None and request.control_image is None
    assert derived["conditioning"] == {
        "mode": "none",
        "reason": "no ControlNet configured",
        "wireframe_artifact_id": "art_wire",
    }


def test_wireframe_becomes_control_hint_with_controlnet() -> None:
    wire = _png(Image.new("RGB", (8, 8), "white"))

    request, derived = build_request(
        "OBJECT_RENDER",
        _payload(wireframe_artifact_id="art_wire"),
        backend=_Backend(supports_controlnet=True),
        settings=SETTINGS,
        load_artifact=lambda _id: wire,
    )

    assert request.control_image is not None and request.control_image.strength == 0.9
    assert request.init_image is None
    assert derived["conditioning"]["mode"] == "controlnet"


def test_default_sampler_means_backend_default() -> None:
    payload = _payload()
    payload["scene_spec"]["settings"]["defaults"]["sampler"] = "default"

    request, _ = build_request(
        "SKETCH", payload, backend=_Backend(), settings=SETTINGS, load_artifact=None
    )

    assert request.sampler is None
    assert "line art" in request.prompt


# --- post-processing ------------------------------------------------------------------


def test_cutout_removes_border_background_but_keeps_white_inside_subject() -> None:
    alpha = cutout_alpha(_subject_on_white())

    assert alpha.getpixel((2, 2)) == 0  # background
    assert alpha.getpixel((20, 20)) == 255  # subject
    # A global brightness threshold made this enclosed white patch transparent.
    assert alpha.getpixel((31, 31)) == 255


def test_renderers_record_seed_and_settings() -> None:
    backend = _Backend()

    obj = ObjectRenderer(backend, SETTINGS).render(
        scene_id="s", job_id="j", input_payload=_payload(seed=5)
    )
    sketch = SketchRenderer(backend, SETTINGS).render(
        scene_id="s", job_id="j", input_payload=_payload(seed=6)
    )

    assert obj.subtype == "RENDER" and obj.mask_subtype == "RMASK"
    assert obj.metadata["seed"] == 5 and obj.metadata["steps"] == 25
    assert obj.adapter_name == "test_object_render_v2"
    assert sketch.subtype == "WIRE" and sketch.metadata["seed"] == 6
    with Image.open(io.BytesIO(obj.png_bytes)) as rendered:
        assert rendered.mode == "RGBA" and rendered.getpixel((1, 1))[3] == 0


# --- fake ComfyUI server --------------------------------------------------------------


class FakeComfyUI:
    """Implements the ComfyUI endpoints the backend uses, recording what it receives."""

    def __init__(self, *, pending_polls=1, history=None, prompt_status=200, prompt_body=None):
        self.uploads: list[bytes] = []
        self.prompts: list[dict] = []
        self.deleted: list[str] = []
        self.polls = 0
        self.pending_polls = pending_polls
        self.history = history
        self.prompt_status = prompt_status
        self.prompt_body = prompt_body
        self.output = _png(_subject_on_white((128, 64)))
        # Foreground mask for the RemoveBackground branch: a centred block.
        mask = Image.new("RGB", (128, 64), "black")
        ImageDraw.Draw(mask).rectangle((40, 16, 87, 47), fill="white")
        self.mask_output = _png(mask)
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                return

            def _send(self, status, body, content_type="application/json"):
                data = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(length)
                path = urlparse(self.path).path
                if path == "/upload/image":
                    fake.uploads.append(body)
                    return self._send(200, {"name": f"up_{len(fake.uploads)}.png", "type": "input"})
                if path == "/prompt":
                    fake.prompts.append(json.loads(body))
                    if fake.prompt_status != 200:
                        return self._send(fake.prompt_status, fake.prompt_body or {})
                    return self._send(200, {"prompt_id": "p1", "number": 1, "node_errors": {}})
                if path == "/queue":
                    fake.deleted.extend(json.loads(body).get("delete", []))
                    return self._send(200, {})
                return self._send(404, {})

            def do_GET(self):
                url = urlparse(self.path)
                if url.path.startswith("/history/"):
                    fake.polls += 1
                    if fake.polls <= fake.pending_polls:
                        return self._send(200, {})
                    if fake.history:
                        return self._send(200, fake.history)
                    outputs = {
                        "out": {"images": [{"filename": "x.png", "subfolder": "", "type": "temp"}]}
                    }
                    if "out_mask" in fake.prompts[-1]["prompt"]:
                        outputs["out_mask"] = {
                            "images": [{"filename": "m.png", "subfolder": "", "type": "temp"}]
                        }
                    return self._send(
                        200,
                        {
                            "p1": {
                                "status": {"status_str": "success", "completed": True},
                                "outputs": outputs,
                            }
                        },
                    )
                if url.path == "/view":
                    query = parse_qs(url.query)
                    assert query["type"] == ["temp"]
                    data = fake.mask_output if query["filename"] == ["m.png"] else fake.output
                    return self._send(200, data, "image/png")
                return self._send(404, {})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()


@pytest.fixture()
def comfy():
    servers: list[FakeComfyUI] = []

    def make(**kwargs) -> FakeComfyUI:
        server = FakeComfyUI(**kwargs)
        servers.append(server)
        return server

    yield make
    for server in servers:
        server.close()


def _comfy_backend(server: FakeComfyUI, **overrides) -> ComfyUIBackend:
    settings = ComfyUISettings(
        base_url=server.url,
        checkpoint="model.safetensors",
        poll_interval_seconds=0.01,
        **overrides,
    )
    return ComfyUIBackend(settings)


def _nodes(workflow: dict) -> dict[str, dict]:
    return {node["class_type"]: node["inputs"] for node in workflow.values()}


def test_comfyui_txt2img_round_trip(comfy) -> None:
    server = comfy(pending_polls=2)

    result = ObjectRenderer(_comfy_backend(server), SETTINGS).render(
        scene_id="s", job_id="j", input_payload=_payload(seed=1234)
    )

    nodes = _nodes(server.prompts[0]["prompt"])
    assert nodes["CheckpointLoaderSimple"]["ckpt_name"] == "model.safetensors"
    assert nodes["EmptyLatentImage"]["width"] > nodes["EmptyLatentImage"]["height"]
    sampler = nodes["KSampler"]
    assert (sampler["seed"], sampler["steps"], sampler["cfg"]) == (1234, 25, 6.5)
    assert sampler["sampler_name"] == "dpmpp_2m" and sampler["denoise"] == 1.0
    assert "PreviewImage" in nodes and "LoadImage" not in nodes
    assert server.polls == 3  # waited while the prompt was pending
    assert result.metadata["mode"] == "txt2img" and result.metadata["seed"] == 1234
    assert result.metadata["checkpoint"] == "model.safetensors"


def test_comfyui_wireframe_img2img(comfy) -> None:
    server = comfy(pending_polls=0)
    wire = _png(Image.new("RGB", (16, 16), "white"))

    result = ObjectRenderer(_comfy_backend(server), SETTINGS).render(
        scene_id="s",
        job_id="j",
        input_payload=_payload(wireframe_artifact_id="art_w"),
        load_artifact=lambda _id: wire,
    )

    nodes = _nodes(server.prompts[0]["prompt"])
    assert len(server.uploads) == 1 and wire in server.uploads[0]
    assert nodes["LoadImage"]["image"] == "up_1.png"
    assert "VAEEncode" in nodes and "EmptyLatentImage" not in nodes
    assert nodes["KSampler"]["denoise"] == 0.6
    assert result.metadata["mode"] == "img2img"
    assert result.metadata["conditioning"]["wireframe_artifact_id"] == "art_w"


def test_comfyui_wireframe_controlnet(comfy) -> None:
    server = comfy(pending_polls=0)
    wire = _png(Image.new("RGB", (16, 16), "white"))

    result = ObjectRenderer(
        _comfy_backend(server, controlnet="scribble.safetensors"), SETTINGS
    ).render(
        scene_id="s",
        job_id="j",
        input_payload=_payload(wireframe_artifact_id="art_w"),
        load_artifact=lambda _id: wire,
    )

    nodes = _nodes(server.prompts[0]["prompt"])
    assert nodes["ControlNetLoader"]["control_net_name"] == "scribble.safetensors"
    assert nodes["ControlNetApplyAdvanced"]["strength"] == 0.9
    assert "ImageInvert" in nodes  # dark-on-white wireframe -> light-on-dark hint
    assert "EmptyLatentImage" in nodes and nodes["KSampler"]["denoise"] == 1.0
    assert result.metadata["mode"] == "txt2img+controlnet"


def test_comfyui_rejected_workflow_is_not_retryable(comfy) -> None:
    server = comfy(prompt_status=400, prompt_body={"error": {"message": "ckpt not found"}})
    request, _ = build_request(
        "SKETCH", _payload(), backend=_Backend(), settings=SETTINGS, load_artifact=None
    )

    with pytest.raises(RuntimeError) as raised:
        _comfy_backend(server).generate(request)

    assert not isinstance(raised.value, RetryableJobError)
    assert "ckpt not found" in str(raised.value)


def test_comfyui_execution_error_surfaces_node_message(comfy) -> None:
    error_status = {
        "status_str": "error",
        "completed": False,
        "messages": [
            [
                "execution_error",
                {"node_type": "KSampler", "exception_message": "CUDA out of memory"},
            ]
        ],
    }
    server = comfy(pending_polls=0, history={"p1": {"status": error_status, "outputs": {}}})
    request, _ = build_request(
        "SKETCH", _payload(), backend=_Backend(), settings=SETTINGS, load_artifact=None
    )

    with pytest.raises(RuntimeError, match="KSampler: CUDA out of memory"):
        _comfy_backend(server).generate(request)


def test_comfyui_timeout_is_retryable_and_dequeues(comfy) -> None:
    server = comfy(pending_polls=10**6)
    request, _ = build_request(
        "SKETCH", _payload(), backend=_Backend(), settings=SETTINGS, load_artifact=None
    )

    with pytest.raises(RetryableJobError, match="did not finish"):
        _comfy_backend(server, timeout_seconds=0.1).generate(request)

    assert server.deleted == ["p1"]


def test_comfyui_unreachable_is_retryable() -> None:
    backend = ComfyUIBackend(
        ComfyUISettings(base_url="http://127.0.0.1:9", checkpoint="m.safetensors")
    )
    request, _ = build_request(
        "SKETCH", _payload(), backend=_Backend(), settings=SETTINGS, load_artifact=None
    )

    with pytest.raises(RetryableJobError):
        backend.generate(request)


# --- SD WebUI ---------------------------------------------------------------------------


def test_a1111_img2img_payload(monkeypatch) -> None:
    sent: list[tuple[str, dict]] = []
    output = __import__("base64").b64encode(_png(_subject_on_white())).decode()

    class Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    def fake_urlopen(req, timeout):
        sent.append((req.full_url, json.loads(req.data)))
        return Response(json.dumps({"images": [output]}).encode())

    monkeypatch.setattr(backend_http.request, "urlopen", fake_urlopen)
    wire = _png(Image.new("RGB", (8, 8), "white"))

    result = ObjectRenderer(SdWebUiBackend(SdWebUiClient("http://sd.local")), SETTINGS).render(
        scene_id="s",
        job_id="j",
        input_payload=_payload(seed=77, wireframe_artifact_id="w"),
        load_artifact=lambda _id: wire,
    )

    url, body = sent[0]
    assert url.endswith("/sdapi/v1/img2img")
    assert body["seed"] == 77 and body["denoising_strength"] == 0.6
    assert body["init_images"] and body["sampler_name"] == "dpmpp_2m"
    assert result.metadata["mode"] == "img2img" and result.metadata["seed"] == 77


# --- backend selection ------------------------------------------------------------------


@pytest.fixture()
def clean_env(monkeypatch):
    for name in (
        "AIIC_IMAGE_BACKEND",
        "AIIC_WIREFRAME_IMG2IMG",
        "AIIC_IMAGE_BACKEND_SKETCH",
        "AIIC_IMAGE_BACKEND_OBJECT_RENDER",
        "SKETCH_ADAPTER_MODE",
        "OBJECT_RENDER_ADAPTER_MODE",
        "COMFYUI_BASE_URL",
        "COMFYUI_CHECKPOINT",
        "A1111_BASE_URL",
    ):
        monkeypatch.delenv(name, raising=False)
    model_adapters.reset_backend_cache()
    yield monkeypatch
    model_adapters.reset_backend_cache()


def test_auto_selection_prefers_comfyui_then_a1111_then_fake(clean_env) -> None:
    assert model_adapters.resolve_backend_name("SKETCH") == "fake"
    clean_env.setenv("A1111_BASE_URL", "http://sd.local")
    assert model_adapters.resolve_backend_name("SKETCH") == "a1111"
    clean_env.setenv("COMFYUI_BASE_URL", "http://comfy.local")
    assert model_adapters.resolve_backend_name("SKETCH") == "comfyui"


def test_explicit_and_per_job_type_selection(clean_env) -> None:
    clean_env.setenv("COMFYUI_BASE_URL", "http://comfy.local")
    clean_env.setenv("AIIC_IMAGE_BACKEND", "fake")
    clean_env.setenv("AIIC_IMAGE_BACKEND_OBJECT_RENDER", "comfyui")

    assert model_adapters.resolve_backend_name("SKETCH") == "fake"
    assert model_adapters.resolve_backend_name("OBJECT_RENDER") == "comfyui"


def test_legacy_mode_variables_still_work(clean_env) -> None:
    clean_env.setenv("SKETCH_ADAPTER_MODE", "real")
    clean_env.setenv("OBJECT_RENDER_ADAPTER_MODE", "fake")
    clean_env.setenv("COMFYUI_BASE_URL", "http://comfy.local")

    assert model_adapters.resolve_backend_name("SKETCH") == "a1111"
    assert model_adapters.resolve_backend_name("OBJECT_RENDER") == "fake"


def test_misconfiguration_fails_clearly(clean_env) -> None:
    clean_env.setenv("AIIC_IMAGE_BACKEND", "midjourney")
    with pytest.raises(ValueError, match="Unknown image backend 'midjourney'"):
        model_adapters.resolve_adapter("SKETCH")

    clean_env.setenv("AIIC_IMAGE_BACKEND", "comfyui")
    clean_env.setenv("COMFYUI_BASE_URL", "http://comfy.local")
    with pytest.raises(ValueError, match="COMFYUI_CHECKPOINT is not set"):
        model_adapters.resolve_adapter("SKETCH")


def test_backends_are_built_once_per_process(clean_env) -> None:
    clean_env.setenv("COMFYUI_BASE_URL", "http://comfy.local")
    clean_env.setenv("COMFYUI_CHECKPOINT", "m.safetensors")

    first = model_adapters.resolve_adapter("SKETCH").backend
    second = model_adapters.resolve_adapter("OBJECT_RENDER").backend

    assert first is second


# --- worker integration -----------------------------------------------------------------


def test_worker_renders_object_through_comfyui_with_selected_wireframe(
    comfy, clean_env, tmp_path: Path
) -> None:
    from _testdb import create_test_engine, dispose_test_engine
    from sqlalchemy.orm import sessionmaker

    server = comfy(pending_polls=1)
    clean_env.setenv("COMFYUI_BASE_URL", server.url)
    clean_env.setenv("COMFYUI_CHECKPOINT", "model.safetensors")
    clean_env.setenv("AIIC_WIREFRAME_IMG2IMG", "true")
    engine = create_test_engine()
    session_local = sessionmaker(bind=engine)
    store = LocalArtifactStore(tmp_path)
    wire = store.create(
        data=_png(Image.new("RGB", (16, 16), "white")),
        filename="w.png",
        content_type="image/png",
        scene_id="scene_w",
        artifact_type="IMAGE",
        subtype="WIRE",
    )
    with session_local() as db:
        db.add(db_models.Project(id="proj_w", name="p"))
        db.flush()
        db.add(
            db_models.Scene(
                id="scene_w",
                project_id="proj_w",
                title="t",
                overarching_prompt="",
                style_preset="default",
                seed_policy="per_job",
            )
        )
        db.flush()
        db.add(
            db_models.Job(
                id="job_w",
                scene_id="scene_w",
                job_type="OBJECT_RENDER",
                status="QUEUED",
                priority=0,
                input_json=_payload(seed=4242, wireframe_artifact_id=wire.id),
                output_artifact_ids=[],
                logs_json=[],
                depends_on_job_ids=[],
            )
        )
        db.commit()
    clean_env.setattr(worker, "get_session_local", lambda: session_local)
    clean_env.setattr(worker, "get_artifact_store", lambda: store)

    assert worker.process_one_job() is True

    with session_local() as db:
        job = db.get(db_models.Job, "job_w")
        assert job.status == "SUCCEEDED"
        render = db.get(db_models.Artifact, job.output_artifact_ids[0])
        assert render.subtype == "RENDER"
        assert render.metadata_json["seed"] == 4242
        assert render.metadata_json["mode"] == "img2img"
        assert render.metadata_json["adapter"] == "comfyui_object_render_v2"
    assert len(server.uploads) == 1  # the selected wireframe was sent as the init image
    dispose_test_engine(engine)


def test_comfyui_background_removal_model_provides_the_cutout(comfy) -> None:
    server = comfy(pending_polls=0)

    result = ObjectRenderer(
        _comfy_backend(server, bg_removal_model="birefnet.safetensors"), SETTINGS
    ).render(scene_id="s", job_id="j", input_payload=_payload())

    nodes = _nodes(server.prompts[0]["prompt"])
    assert nodes["LoadBackgroundRemovalModel"]["bg_removal_name"] == "birefnet.safetensors"
    assert "RemoveBackground" in nodes and "MaskToImage" in nodes
    assert result.metadata["cutout"] == "birefnet.safetensors"
    with Image.open(io.BytesIO(result.png_bytes)) as rendered:
        assert rendered.getpixel((60, 30))[3] == 255  # inside the model's mask
        assert rendered.getpixel((10, 30))[3] == 0  # outside it
    with Image.open(io.BytesIO(result.mask_png_bytes)) as mask:
        assert mask.getpixel((60, 30)) == 255


def test_sketches_never_request_background_removal(comfy) -> None:
    server = comfy(pending_polls=0)

    SketchRenderer(
        _comfy_backend(server, bg_removal_model="birefnet.safetensors"), SETTINGS
    ).render(scene_id="s", job_id="j", input_payload=_payload())

    assert "RemoveBackground" not in _nodes(server.prompts[0]["prompt"])


def test_heuristic_cutout_is_used_and_recorded_without_a_model(comfy) -> None:
    server = comfy(pending_polls=0)

    result = ObjectRenderer(_comfy_backend(server), SETTINGS).render(
        scene_id="s", job_id="j", input_payload=_payload()
    )

    assert "RemoveBackground" not in _nodes(server.prompts[0]["prompt"])
    assert result.metadata["cutout"] == "heuristic"


def test_heuristic_cutout_handles_grey_vignetted_backdrops() -> None:
    # Studio backdrop from ~130 (corners) to ~235 (centre), like SDXL produces for
    # "plain white background", with a saturated subject in the middle.
    size = 96
    backdrop = Image.radial_gradient("L").resize((size, size)).point(lambda v: 235 - v // 2)
    image = Image.merge("RGB", (backdrop, backdrop, backdrop))
    ImageDraw.Draw(image).ellipse((32, 32, 63, 63), fill=(200, 30, 30))

    alpha = cutout_alpha(image)

    assert alpha.getpixel((3, 3)) == 0  # dark grey corner: background
    assert alpha.getpixel((20, 48)) == 0  # light grey near the subject: background
    assert alpha.getpixel((48, 48)) == 255  # subject
