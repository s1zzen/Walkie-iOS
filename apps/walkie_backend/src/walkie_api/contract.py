import functools

import jsonschema
import yaml
from pydantic import JsonValue
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012, Schema

from walkie_api.settings import get_settings

CONTRACT_URI = "urn:walkie:openapi"


@functools.cache
def _document() -> dict[str, JsonValue]:
    document = yaml.safe_load(get_settings().openapi_path.read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    return document


@functools.cache
def _registry() -> Registry[Schema]:
    resource: Resource[Schema] = Resource.from_contents(_document(), default_specification=DRAFT202012)
    registry: Registry[Schema] = Registry().with_resource(CONTRACT_URI, resource)
    return registry


def request_body_validator(path: str, method: str) -> jsonschema.Draft202012Validator | None:
    """Валидатор тела запроса по схеме операции из openapi.yml; None – у операции нет JSON-тела."""
    paths = _document().get("paths")
    operation = _get(_get(paths, path), method.lower())
    schema = _get(_get(_get(_get(operation, "requestBody"), "content"), "application/json"), "schema")
    if not isinstance(schema, dict):
        return None
    pointer = schema.get("$ref")
    root: dict[str, JsonValue] = {"$ref": f"{CONTRACT_URI}{pointer}"} if isinstance(pointer, str) else schema
    return jsonschema.Draft202012Validator(
        root, registry=_registry(), format_checker=jsonschema.Draft202012Validator.FORMAT_CHECKER
    )


def _get(node: JsonValue | None, key: str) -> JsonValue | None:
    return node.get(key) if isinstance(node, dict) else None
