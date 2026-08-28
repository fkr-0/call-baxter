from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

PrimitiveType = Literal[
    'string',
    'integer',
    'number',
    'boolean',
    'object',
    'json_object',
    'array',
    'datetime',
]


class ContextFieldSpec(BaseModel):
    name: str
    type: PrimitiveType
    description: str


class ContextSpec(BaseModel):
    required: list[ContextFieldSpec] = Field(default_factory=list)
    optional: list[ContextFieldSpec] = Field(default_factory=list)

    def validate_payload(self, payload: dict[str, Any]) -> list[str]:
        errors: list[str] = []
        for field in self.required:
            if field.name not in payload:
                errors.append(f'missing required field: {field.name}')
                continue
            if not _matches_type(payload[field.name], field.type):
                errors.append(f'invalid type for field {field.name}: expected {field.type}')
        for field in self.optional:
            if field.name not in payload or payload[field.name] is None:
                continue
            if not _matches_type(payload[field.name], field.type):
                errors.append(f'invalid type for field {field.name}: expected {field.type}')
        return errors

    def as_dict(self) -> dict[str, list[dict[str, str]]]:
        return {
            'required': [field.model_dump() for field in self.required],
            'optional': [field.model_dump() for field in self.optional],
        }


def _matches_type(value: Any, type_name: PrimitiveType) -> bool:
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
    if type_name == 'json_object':
        if isinstance(value, dict):
            return True
        if isinstance(value, str):
            try:
                return isinstance(json.loads(value), dict)
            except json.JSONDecodeError:
                return False
        return False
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
