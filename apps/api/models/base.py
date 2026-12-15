from pydantic import BaseModel, ConfigDict


class ApiModel(BaseModel):
    """Base for every model exposed through the API (and so the generated TS types).

    ``json_schema_serialization_defaults_required`` marks fields that have defaults
    as *required* in the response (serialization) schema, because responses always
    include them. FastAPI then emits separate ``-Input``/``-Output`` schemas where
    they differ, so the generated TypeScript knows e.g. that a SceneSpec read from
    the API always has ``layers``, while one sent to it may omit them.
    """

    model_config = ConfigDict(json_schema_serialization_defaults_required=True)
