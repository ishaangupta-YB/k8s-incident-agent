"""Lightweight tool-call validation against ``LLMRequest.tools`` (no jsonschema dependency).

Covers what Pydantic-generated and hand-written tool schemas use: ``type`` (single or list),
``required``, ``properties``, ``additionalProperties: false``, ``enum``, ``const``, ``items``,
``anyOf`` / ``oneOf`` / ``allOf`` and local ``$ref`` to ``#/$defs/...`` or
``#/definitions/...``. Numeric bounds and string formats are left to the tool's own Pydantic
model, which runs again before any tool executes.

An unknown tool name is **not** invalid output: it passes through and policy denies it
(E13, ADR-011).
"""

from __future__ import annotations

from typing import Any

from app.contracts.llm import LLMError, LLMErrorKind, LLMRequest, LLMResponse

_MAX_ERRORS = 8
_TYPES: dict[str, tuple[type, ...]] = {
    "object": (dict,),
    "array": (list,),
    "string": (str,),
    "boolean": (bool,),
    "null": (type(None),),
}


def _type_ok(value: Any, name: str) -> bool:
    if name == "integer":
        return (isinstance(value, int) and not isinstance(value, bool)) or (
            isinstance(value, float) and value.is_integer()
        )
    if name == "number":
        return isinstance(value, int | float) and not isinstance(value, bool)
    expected = _TYPES.get(name)
    return True if expected is None else isinstance(value, expected)


def _resolve(schema: dict[str, Any], root: dict[str, Any]) -> dict[str, Any]:
    seen = 0
    while isinstance(schema, dict) and "$ref" in schema and seen < 20:
        ref = schema["$ref"]
        if not isinstance(ref, str) or not ref.startswith("#/"):
            return {}
        node: Any = root
        for key in ref[2:].split("/"):
            node = node.get(key, {}) if isinstance(node, dict) else {}
        schema = node if isinstance(node, dict) else {}
        seen += 1
    return schema if isinstance(schema, dict) else {}


def check(value: Any, schema: dict[str, Any], root: dict[str, Any], path: str = "") -> list[str]:
    """Return human-readable problems (empty when ``value`` fits ``schema``)."""
    schema = _resolve(schema, root)
    where = path or "arguments"
    for key in ("anyOf", "oneOf"):
        if key in schema:
            branches = [check(value, s, root, path) for s in schema[key]]
            if not any(not b for b in branches):
                return [f"{where}: does not match any allowed shape"]
    errors: list[str] = []
    for sub in schema.get("allOf", []):
        errors += check(value, sub, root, path)
    if "const" in schema and value != schema["const"]:
        errors.append(f"{where}: must be {schema['const']!r}")
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{where}: must be one of {schema['enum']!r}")
    kinds = schema.get("type")
    if kinds is not None:
        names = kinds if isinstance(kinds, list) else [kinds]
        if not any(_type_ok(value, n) for n in names):
            errors.append(f"{where}: expected {' or '.join(names)}, got {type(value).__name__}")
            return errors
    if isinstance(value, dict):
        props: dict[str, Any] = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in value:
                errors.append(f"{where}: missing required field {key!r}")
        extra = schema.get("additionalProperties", True)
        for key, item in value.items():
            sub_path = f"{path}.{key}" if path else key
            if key in props:
                errors += check(item, props[key], root, sub_path)
            elif extra is False:
                errors.append(f"{where}: unexpected field {key!r}")
            elif isinstance(extra, dict):
                errors += check(item, extra, root, sub_path)
    elif isinstance(value, list) and isinstance(schema.get("items"), dict):
        for i, item in enumerate(value):
            errors += check(item, schema["items"], root, f"{path}[{i}]")
    return errors


def validate_response(resp: LLMResponse, req: LLMRequest) -> None:
    """Raise ``LLMError(INVALID_OUTPUT)`` if a registered tool's args fail its schema, or if
    ``tool_choice="required"`` got no tool call."""
    if req.tool_choice == "required" and req.tools and not resp.tool_calls:
        raise LLMError(
            LLMErrorKind.INVALID_OUTPUT,
            "a tool call was required but the reply had none",
            provider=resp.provider,
        )
    specs = {t.name: t.json_schema for t in req.tools}
    problems: list[str] = []
    for call in resp.tool_calls:
        schema = specs.get(call.name)
        if schema is None:
            continue  # unknown tool: policy denies it (ADR-011)
        problems += [f"{call.name}: {p}" for p in check(call.args, schema, schema)]
    if problems:
        raise LLMError(
            LLMErrorKind.INVALID_OUTPUT,
            "tool arguments do not match the schema: " + "; ".join(problems[:_MAX_ERRORS]),
            provider=resp.provider,
        )
