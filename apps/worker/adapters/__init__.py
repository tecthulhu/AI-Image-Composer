"""Image generation backends and the job renderers that use them.

- ``base``: the typed request/result shared by every backend.
- ``a1111`` / ``comfyui``: backends that turn a GenerationRequest into an image.
- ``renderers``: backend-agnostic job logic (prompting, sizing, seeds, wireframe
  conditioning, post-processing into wireframes or RGBA cutouts).
- ``registry``: which backend serves which job type (configured by environment).
"""
