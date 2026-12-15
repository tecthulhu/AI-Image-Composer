from enum import Enum
from typing import Literal

from apps.api.models.base import ApiModel
from pydantic import ConfigDict, Field, field_validator

# Upper bounds keep a single request from exhausting worker memory (an RGBA canvas
# of MAX_CANVAS_SIDE^2 is 64 MiB) while staying far above what the editor produces.
MAX_CANVAS_SIDE = 4096
MAX_OBJECT_SIDE = 2 * MAX_CANVAS_SIDE
MAX_PROMPT_CHARS = 8000
MAX_NAME_CHARS = 255
MAX_LAYERS = 200
MAX_OBJECTS = 500
MAX_RELATIONS = 2000
MAX_ZONES = 100
MAX_LASSO_POINTS = 1000
MAX_SPEC_ARTIFACTS = 5000
MAX_SPEC_JOBS = 5000


class LayerType(str, Enum):
    BACKGROUND = "BACKGROUND"
    OBJECT = "OBJECT"
    MASK = "MASK"
    COMPOSITE = "COMPOSITE"
    ZONE = "ZONE"


class ObjectStatus(str, Enum):
    DRAFT = "DRAFT"
    WIREFRAME_ONLY = "WIREFRAME_ONLY"
    RENDERED = "RENDERED"
    LOCKED = "LOCKED"


class Predicate(str, Enum):
    FACES = "FACES"
    LOOKING_AT = "LOOKING_AT"
    LEFT_OF = "LEFT_OF"
    RIGHT_OF = "RIGHT_OF"
    ABOVE = "ABOVE"
    BELOW = "BELOW"
    IN_FRONT_OF = "IN_FRONT_OF"
    BEHIND = "BEHIND"
    NEAR = "NEAR"
    HOLDING = "HOLDING"
    SITTING_ON = "SITTING_ON"
    ATTACHED_TO = "ATTACHED_TO"


class ConstraintRule(str, Enum):
    HARD = "HARD"
    SOFT = "SOFT"


class JobType(str, Enum):
    SKETCH = "SKETCH"
    OBJECT_RENDER = "OBJECT_RENDER"
    FINAL_COMPOSITE = "FINAL_COMPOSITE"
    ZONE_RENDER = "ZONE_RENDER"
    TILE_RENDER = "TILE_RENDER"
    REFINE = "REFINE"


class JobStatus(str, Enum):
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELED = "CANCELED"


class ArtifactType(str, Enum):
    IMAGE = "IMAGE"
    MASK = "MASK"
    THUMBNAIL = "THUMBNAIL"
    DEPTH = "DEPTH"
    NORMAL = "NORMAL"
    TILE = "TILE"


class Scene(ApiModel):
    id: str
    title: str = Field(max_length=MAX_NAME_CHARS)
    overarching_prompt: str = Field(max_length=MAX_PROMPT_CHARS)
    negative_prompt: str | None = Field(default="", max_length=MAX_PROMPT_CHARS)
    style_preset: str = Field(default="default", max_length=64)

    @field_validator("style_preset", mode="before")
    @classmethod
    def _default_style_preset(cls, value: object) -> object:
        # Older clients send null; the scenes table requires a value.
        return "default" if value is None or value == "" else value

    created_at: str | None = None
    updated_at: str | None = None


class CanvasSettings(ApiModel):
    width: int = Field(default=1024, ge=1, le=MAX_CANVAS_SIDE)
    height: int = Field(default=1024, ge=1, le=MAX_CANVAS_SIDE)
    background_color: str = "transparent"


class DefaultGenerationSettings(ApiModel):
    seed_policy: str = "per_job"
    sampler: str = "default"
    steps: int = Field(default=30, ge=1, le=150)
    cfg_scale: float = Field(default=7.0, ge=0, le=30)
    refine_strength: float = Field(default=0.25, ge=0, le=1)
    palette_preset: str = "balanced_warm"
    lighting_profile: str = "soft_indoor"
    harmonization_strength: float = Field(default=0.6, ge=0, le=1)


class ModelAdapterSettings(ApiModel):
    sketch_adapter: str = "fake_sketch_v1"
    object_render_adapter: str = "fake_object_v1"
    composite_adapter: str = "simple_alpha_v1"
    zone_adapter: str = "simple_zone_v1"


class SceneSettings(ApiModel):
    units: str = "px"
    canvas: CanvasSettings = Field(default_factory=CanvasSettings)
    defaults: DefaultGenerationSettings = Field(default_factory=DefaultGenerationSettings)
    models: ModelAdapterSettings = Field(default_factory=ModelAdapterSettings)


class Layer(ApiModel):
    id: str
    type: LayerType
    name: str
    order: int
    visible: bool = True
    locked: bool = False
    metadata: dict[str, object] = Field(default_factory=dict)


class ObjectTransform(ApiModel):
    x: float = 0
    y: float = 0
    scale_x: float = Field(default=1.0, ge=0.01, le=20)
    scale_y: float = Field(default=1.0, ge=0.01, le=20)
    rotation_deg: float = 0.0
    z_index: int = 0
    anchor: str = "center"
    width: float = Field(default=120, ge=1, le=MAX_OBJECT_SIDE)
    height: float = Field(default=84, ge=1, le=MAX_OBJECT_SIDE)


class ArtifactRef(ApiModel):
    artifact_id: str
    mask_artifact_id: str | None = None
    version: int = 1


class SceneObject(ApiModel):
    id: str
    layer_id: str
    name: str = Field(max_length=MAX_NAME_CHARS)
    kind: str
    prompt: str = Field(max_length=MAX_PROMPT_CHARS)
    negative_prompt: str | None = Field(default="", max_length=MAX_PROMPT_CHARS)
    transform: ObjectTransform = Field(default_factory=ObjectTransform)
    wireframe: ArtifactRef | None = None
    render: ArtifactRef | None = None
    status: ObjectStatus = ObjectStatus.DRAFT
    metadata: dict[str, object] = Field(default_factory=dict)


class Relation(ApiModel):
    id: str
    subject_object_id: str
    predicate: Predicate
    object_object_id: str
    strength: float = Field(default=1.0, ge=0, le=1)
    notes: str | None = ""


class ZonePoint(ApiModel):
    x: float
    y: float


class ZoneShape(ApiModel):
    type: Literal["rect", "lasso"] = "rect"
    x: float
    y: float
    width: float = Field(ge=1, le=MAX_OBJECT_SIDE)
    height: float = Field(ge=1, le=MAX_OBJECT_SIDE)
    points: list[ZonePoint] = Field(default_factory=list, max_length=MAX_LASSO_POINTS)


class Zone(ApiModel):
    id: str
    name: str
    selection_mode: Literal["AUTO", "MANUAL"] = "AUTO"
    shape: ZoneShape
    included_object_ids: list[str] = Field(default_factory=list)
    guidance_prompt: str | None = ""
    negative_prompt: str | None = ""


class ConstraintScope(ApiModel):
    type: str
    relation_id: str | None = None
    object_id: str | None = None
    zone_id: str | None = None


class Constraint(ApiModel):
    id: str
    scope: ConstraintScope
    rule: ConstraintRule
    weight: float = Field(default=0.5, ge=0, le=1)
    message: str


class Artifact(ApiModel):
    id: str
    type: ArtifactType
    subtype: str | None = None
    uri: str
    width: int = Field(ge=1)
    height: int = Field(ge=1)
    format: str
    created_at: str | None = None
    metadata: dict[str, object] = Field(default_factory=dict)


class JobInput(ApiModel):
    scene_version: int | None = None
    target_object_id: str | None = None
    target_zone_id: str | None = None
    adapter: str | None = None
    params: dict[str, object] = Field(default_factory=dict)


class JobOutputs(ApiModel):
    primary_artifact_id: str | None = None
    mask_artifact_id: str | None = None


class Job(ApiModel):
    id: str
    type: JobType
    status: JobStatus
    created_at: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    input_hash: str | None = None
    input: JobInput = Field(default_factory=JobInput)
    outputs: JobOutputs = Field(default_factory=JobOutputs)
    error: str | None = None
    logs: list[str] = Field(default_factory=list)


class History(ApiModel):
    scene_version: int = 1
    notes: str | None = ""


class SceneSpec(ApiModel):
    model_config = ConfigDict(extra="allow")

    schema_version: str = "0.1.0"
    scene: Scene
    layers: list[Layer] = Field(default_factory=list, max_length=MAX_LAYERS)
    objects: list[SceneObject] = Field(default_factory=list, max_length=MAX_OBJECTS)
    relations: list[Relation] = Field(default_factory=list, max_length=MAX_RELATIONS)
    artifacts: list[Artifact] = Field(default_factory=list, max_length=MAX_SPEC_ARTIFACTS)
    jobs: list[Job] = Field(default_factory=list, max_length=MAX_SPEC_JOBS)
    zones: list[Zone] = Field(default_factory=list, max_length=MAX_ZONES)
    constraints: list[Constraint] = Field(default_factory=list)
    settings: SceneSettings = Field(default_factory=SceneSettings)
    history: History = Field(default_factory=History)


def reference_errors(spec: SceneSpec) -> list[str]:
    """Dangling cross-references in a spec (checked on writes, not on reads).

    Kept out of model validation so specs saved before these checks existed still load.
    """
    errors: list[str] = []
    layer_ids = {layer.id for layer in spec.layers}
    object_ids = {obj.id for obj in spec.objects}
    for obj in spec.objects:
        if obj.layer_id not in layer_ids:
            errors.append(f"object {obj.id} references unknown layer {obj.layer_id}")
    for relation in spec.relations:
        for role, ref in (
            ("subject", relation.subject_object_id),
            ("object", relation.object_object_id),
        ):
            if ref not in object_ids:
                errors.append(f"relation {relation.id} {role} references unknown object {ref}")
    for zone in spec.zones:
        for ref in zone.included_object_ids:
            if ref not in object_ids:
                errors.append(f"zone {zone.id} includes unknown object {ref}")
    return errors
