from __future__ import annotations

from datetime import datetime
from typing import Any


def validate_payload(context_spec: Any, payload: dict[str, Any]) -> list[str]:
    validate_payload_fn = getattr(context_spec, 'validate_payload', None)
    if callable(validate_payload_fn):
        result = validate_payload_fn(payload)
        return list(result) if isinstance(result, list) else []

    # Compatibility path: accept plugin-local ContextSpec models that expose
    # required/optional field lists but do not implement validate_payload().
    errors: list[str] = []
    required = getattr(context_spec, 'required', []) or []
    optional = getattr(context_spec, 'optional', []) or []

    for field_spec in required:
        name = _field_attr(field_spec, 'name')
        type_name = _field_attr(field_spec, 'type')
        if not isinstance(name, str):
            continue
        if name not in payload:
            errors.append(f'missing required field: {name}')
            continue
        if isinstance(type_name, str) and not _matches_declared_type(payload[name], type_name):
            errors.append(f'invalid type for field {name}: expected {type_name}')

    for field_spec in optional:
        name = _field_attr(field_spec, 'name')
        type_name = _field_attr(field_spec, 'type')
        if not isinstance(name, str) or name not in payload:
            continue
        if payload[name] is None:
            continue
        if isinstance(type_name, str) and not _matches_declared_type(payload[name], type_name):
            errors.append(f'invalid type for field {name}: expected {type_name}')
    return errors


def _field_attr(field: Any, key: str) -> Any:
    if isinstance(field, dict):
        return field.get(key)
    return getattr(field, key, None)


def _matches_declared_type(value: Any, type_name: str) -> bool:
    if type_name == 'string':
        return isinstance(value, str)
    if type_name == 'integer':
        return isinstance(value, int) and not isinstance(value, bool)
    if type_name == 'number':
        return (isinstance(value, int) or isinstance(value, float)) and not isinstance(value, bool)
    if type_name == 'boolean':
        return isinstance(value, bool)
    if type_name == 'object':
        return isinstance(value, dict)
    if type_name == 'array':
        return isinstance(value, list)
    if type_name == 'datetime':
        if isinstance(value, datetime):
            return True
        if isinstance(value, str):
            try:
                datetime.fromisoformat(value.replace('Z', '+00:00'))
                return True
            except ValueError:
                return False
        return False
    return True
