import json
from functools import cache
from importlib.resources import files
from pathlib import Path
from typing import Annotated, Literal, Self

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError as SchemaValidationError
from jsonschema.protocols import Validator
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic import ValidationError as ModelValidationError
from pydantic.alias_generators import to_camel
from pydantic_core import PydanticCustomError
from referencing import Registry
from referencing.jsonschema import DRAFT202012


def _integer(value: object) -> object:
    # JSON Schema integers include numbers such as 1.0 with no fractional part.
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


WireInt = Annotated[int, BeforeValidator(_integer)]
_SCHEMA_VALIDATED = object()


class WireModel(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_camel,
        validate_by_alias=True,
        validate_by_name=False,
        serialize_by_alias=True,
        extra="forbid",
        strict=True,
        allow_inf_nan=False,
    )

    def _wire_data(self) -> dict[str, object]:
        return self.model_dump(mode="json", by_alias=True, exclude_unset=True)

    @model_validator(mode="after")
    def _validate_schema(self, info: ValidationInfo) -> Self:
        if info.context is _SCHEMA_VALIDATED:
            return self
        validator = _validator(type(self).__name__)
        if validator is not None:
            try:
                validator.validate(self._wire_data())
            except SchemaValidationError as error:
                raise ValueError(f"{error.json_path}: {error.message}") from error
        return self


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
def _validator(name: str) -> Validator | None:
    schemas = _schemas()
    definitions = schemas["Workflow Audit v1 Definitions"]
    registry = Registry().with_resource(
        str(definitions["$id"]), DRAFT202012.create_resource(definitions)
    )
    if name in schemas:
        return Draft202012Validator(schemas[name], registry=registry)
    entries = definitions["$defs"]
    if isinstance(entries, dict) and name in entries:
        return Draft202012Validator(
            {"$ref": f"{definitions['$id']}#/$defs/{name}"}, registry=registry
        )
    return None


class Contract(WireModel):
    schema_version: Literal[1]

    @field_validator("schema_version", mode="before")
    @classmethod
    def _reject_boolean_version(cls, value: object) -> object:
        # Pydantic's integer literal would otherwise treat True as 1.
        if isinstance(value, bool):
            raise PydanticCustomError("literal_error", "schemaVersion must be 1")
        return value

    @classmethod
    def from_wire(cls, value: object) -> Self:
        """Validate decoded JSON against the canonical schema and bind it to a model."""
        validator = _validator(cls.__name__)
        if validator is None:
            raise TypeError(f"No wire schema registered for {cls.__name__}")
        validator.validate(value)
        try:
            return cls.model_validate(
                value, by_alias=True, by_name=False, context=_SCHEMA_VALIDATED
            )
        except ModelValidationError as error:
            raise SchemaValidationError(str(error)) from error

    def to_wire(self) -> dict[str, object]:
        """Emit validated camelCase JSON data, preserving absent optional fields."""
        value = self._wire_data()
        type(self).from_wire(value)
        return value
