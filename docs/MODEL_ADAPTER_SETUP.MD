# Image Generation Backends

The worker produces `SKETCH` (wireframe) and `OBJECT_RENDER` (RGBA cutout) artifacts with an image backend. The other job types (`ZONE_RENDER`, `REFINE`, `FINAL_COMPOSITE`) are image processing in the worker and need no backend.

| Backend   | Status      | Notes                                                          |
| --------- | ----------- | -------------------------------------------------------------- |
| `comfyui` | Recommended | txt2img, img2img, and optional ControlNet; core nodes only     |
| `a1111`   | Supported   | Automatic1111-compatible SD WebUI: txt2img and img2img         |
| `fake`    | Default     | Instant placeholder images; used when no backend is configured |

## Choosing a backend

| Variable                           | Values                              | Default |
| ---------------------------------- | ----------------------------------- | ------- |
| `AIIC_IMAGE_BACKEND`               | `auto`, `comfyui`, `a1111`, `fake`  | `auto`  |
| `AIIC_IMAGE_BACKEND_SKETCH`        | per-job-type override (same values) | —       |
| `AIIC_IMAGE_BACKEND_OBJECT_RENDER` | per-job-type override (same values) | —       |

With `auto`, the worker uses ComfyUI if `COMFYUI_BASE_URL` is set, else SD WebUI if `A1111_BASE_URL` is set, else `fake`. The legacy `SKETCH_ADAPTER_MODE` and `OBJECT_RENDER_ADAPTER_MODE` variables still work (`real` means SD WebUI). Backends are created once per worker process. A misconfiguration, such as an unknown backend or a missing checkpoint, fails the job with a clear error.

## ComfyUI

1. Run ComfyUI and put at least one checkpoint in `models/checkpoints`.
2. Configure the worker:

   ```bash
   export COMFYUI_BASE_URL="http://127.0.0.1:8188"     # from containers: http://host.docker.internal:8188
   export COMFYUI_CHECKPOINT="sd_xl_base_1.0.safetensors"
   export AIIC_GEN_BASE_RESOLUTION=1024                 # 512 for SD 1.5 checkpoints
   ```

The worker builds an API-format workflow from core nodes: `CheckpointLoaderSimple`, `CLIPTextEncode`, `EmptyLatentImage` or `LoadImage`+`ImageScale`+`VAEEncode`, `KSampler`, `VAEDecode`, and `PreviewImage`. It uploads conditioning images to `/upload/image`, queues the workflow on `/prompt`, polls `/history`, and downloads the result from `/view`. Results go to ComfyUI's temp folder, not its outputs.

| Variable                    | Default  | Meaning                                                                  |
| --------------------------- | -------- | ------------------------------------------------------------------------ |
| `COMFYUI_CONTROLNET`        | —        | ControlNet model file (scribble/lineart). Enables wireframe ControlNet   |
| `COMFYUI_CONTROLNET_INVERT` | `true`   | Invert wireframes (dark-on-white) to the light-on-dark hints most expect |
| `COMFYUI_SCHEDULER`         | `normal` | KSampler scheduler                                                       |
| `COMFYUI_TIMEOUT_SECONDS`   | `600`    | Give up (and drop the prompt from ComfyUI's queue) after this            |

## SD WebUI (Automatic1111)

```bash
export A1111_BASE_URL="http://127.0.0.1:7860"
```

The worker uses `POST /sdapi/v1/txt2img`, or `/img2img` when a wireframe is used as the init image.

## What every backend gets

- **Prompts:** the compiled prompt (scene + object + relations), plus a style prefix. Sketches use clean line art on white. Objects use an isolated subject on a plain white background, which makes the cutout reliable.
- **Size:** about `AIIC_GEN_BASE_RESOLUTION²` pixels in the target object's aspect ratio, in multiples of 64. It used to be a fixed 512×512 that was then stretched onto the object.
- **Settings:** `steps`, `cfg_scale` and `sampler` come from the scene's `settings.defaults`. A sampler of `default` means the backend's default. Sampler names are backend-specific, for example ComfyUI `dpmpp_2m` versus A1111 `DPM++ 2M`.
- **Seed:** the job's `input.seed` if given, else a scene `seed_policy` of `fixed:<n>`, else random. **The seed is always recorded** in the artifact metadata, together with steps, cfg, size, prompt, backend, checkpoint and mode, so a result can be reproduced.
- **Wireframe conditioning** for `OBJECT_RENDER` jobs with a selected wireframe:
  - As a ControlNet hint (`AIIC_WIREFRAME_CONTROL_STRENGTH`, default 0.85) when the backend has ControlNet configured.
  - Otherwise as the img2img init image (`AIIC_WIREFRAME_DENOISE`, default 0.75).
- **Cutouts:** the near-white background _connected to the image border_ becomes transparent, with a slightly softened edge. White areas inside the subject stay opaque; the old global brightness threshold punched holes in them.
- **Failures:** "server down", timeouts, 429 and 5xx are retried by the job queue with backoff (`docs/JOB_QUEUE.MD`). A workflow the backend rejects (for example an unknown checkpoint) or an execution error (for example running out of GPU memory) fails the job, with the backend's message in the job error.

## Code

- `apps/worker/adapters/base.py`: `GenerationRequest`, `GeneratedImage`, `AdapterResult`, and the `ImageBackend` protocol.
- `apps/worker/adapters/comfyui.py` and `a1111.py`: the backends.
- `apps/worker/adapters/renderers.py`: backend-agnostic job logic (request building, post-processing).
- `apps/worker/model_adapters.py`: backend selection and caching.

Adding a backend means implementing `ImageBackend.generate` and registering it in `BACKEND_FACTORIES`.
