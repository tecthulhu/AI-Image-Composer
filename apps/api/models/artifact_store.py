from apps.api.models.base import ApiModel


class ArtifactRecord(ApiModel):
    id: str
    scene_id: str | None = None
    type: str
    subtype: str | None = None
    uri: str
    filename: str
    format: str
    content_type: str | None = None
    size_bytes: int
    checksum_sha256: str
    immutable: bool = False
    created_at: str
