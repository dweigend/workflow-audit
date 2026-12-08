import json
from functools import cache
from importlib.resources import files
from pathlib import Path
from typing import Annotated, Literal, Self

from jsonschema import Draft202012Validator
from jsonschema.protocols import Validator
from pydantic import BaseModel, BeforeValidator, ConfigDict
from pydantic.alias_generators import to_camel
from referencing import Registry
from referencing.jsonschema import DRAFT202012


def _integer(value: object) -> object:
    # JSON Schema integers include numbers such as 1.0 with no fractional part.
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


WireInt = Annotated[int, BeforeValidator(_integer)]


class WireModel(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_camel,
        validate_by_name=True,
        serialize_by_alias=True,
        extra="forbid",
        strict=True,
        allow_inf_nan=False,
    )


@cache
def _schemas() -> dict[str, dict[str, object]]:
    directory = files("workflow_audit_contracts").joinpath("schemas", "v1")
    if not directory.is_dir():
        directory = Path(__file__).resolve().parents[3] / "schemas" / "v1"
    result: dict[str, dict[str, object]] = {}
    for entry in directory.iterdir():
        if entry.name.endswith(".schema.json"):
            schema = json.loads(entry.read_text(encoding="utf-8"))
            result[schema["title"]] = schema
    return result


@cache
def _validator(name: str) -> Validator:
    schemas = _schemas()
    definitions = schemas["Workflow Audit v1 Definitions"]
    registry = Registry().with_resource(
        str(definitions["$id"]), DRAFT202012.create_resource(definitions)
    )
    return Draft202012Validator(schemas[name], registry=registry)


class Contract(WireModel):
    schema_version: Literal[1]

    @classmethod
    def from_wire(cls, value: object) -> Self:
        """Validate decoded JSON against the canonical schema and bind it to a model."""
        _validator(cls.__name__).validate(value)
        return cls.model_validate(value, by_alias=True, by_name=False)

    def to_wire(self) -> dict[str, object]:
        """Emit validated camelCase JSON data, preserving absent optional fields."""
        value = self.model_dump(mode="json", by_alias=True, exclude_unset=True)
        _validator(type(self).__name__).validate(value)
        return value
