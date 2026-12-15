from apps.api.models.base import ApiModel
from apps.api.models.scenespec import MAX_PROMPT_CHARS, SceneSpec
from pydantic import Field


class ProjectCreate(ApiModel):
    name: str = Field(min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=MAX_PROMPT_CHARS)


class ProjectRead(ApiModel):
    id: str
    name: str
    description: str | None = None
    created_at: str | None = None
    archived_at: str | None = None


class SceneCreate(ApiModel):
    project_id: str
    title: str = Field(min_length=1, max_length=255)
    overarching_prompt: str = Field(default="", max_length=MAX_PROMPT_CHARS)
    style_preset: str = Field(default="default", min_length=1, max_length=64)
    seed_policy: str = Field(default="per_job", min_length=1, max_length=64)


class SceneRead(ApiModel):
    id: str
    project_id: str
    title: str
    overarching_prompt: str
    style_preset: str
    seed_policy: str
    created_at: str | None = None
    updated_at: str | None = None


class SceneVersionRead(ApiModel):
    id: str
    scene_id: str
    version_number: int
    created_at: str | None = None


class SceneVersionCreateResponse(ApiModel):
    version: SceneVersionRead
    scene_spec: SceneSpec
