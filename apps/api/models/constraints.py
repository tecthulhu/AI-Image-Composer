from apps.api.models.base import ApiModel


class RelationConflictRead(ApiModel):
    conflict_type: str
    message: str
    relation_ids: list[str]
    suggestions: list[str]
