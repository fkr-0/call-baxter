from __future__ import annotations

import json
from datetime import datetime
from typing import Any, TypeVar

from ..errors import JsonFieldDecodeError

T = TypeVar('T')
_MISSING = object()


def validate_limit(limit: int, *, maximum: int = 1000) -> int:
    if not 1 <= limit <= maximum:
        raise ValueError(f'limit must be between 1 and {maximum}')
    return limit


def parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def parse_json_field(value: str | None, *, field_name: str, record_ref: str | None = None, default: T | object = _MISSING) -> Any | T:
    if value is None:
        if default is _MISSING:
            raise JsonFieldDecodeError(field_name, record_ref)
        return default
    try:
        return json.loads(value)
    except json.JSONDecodeError as exc:
        raise JsonFieldDecodeError(field_name, record_ref) from exc
