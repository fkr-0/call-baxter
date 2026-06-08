from __future__ import annotations

import json
from dataclasses import asdict, is_dataclass
from datetime import datetime
from typing import Any

try:
    import yaml
except Exception:  # pragma: no cover
    yaml = None

from pydantic import BaseModel


def _normalize(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode='json')
    if is_dataclass(value):
        return asdict(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, list):
        return [_normalize(item) for item in value]
    if isinstance(value, dict):
        return {key: _normalize(item) for key, item in value.items()}
    return value


def render_json(value: Any) -> str:
    return json.dumps(_normalize(value), indent=2, ensure_ascii=False, sort_keys=True)


def render_yaml(value: Any) -> str:
    if yaml is None:  # pragma: no cover
        raise RuntimeError('PyYAML is not installed')
    return yaml.safe_dump(_normalize(value), allow_unicode=True, sort_keys=False)


def render_short_messages(items: list[BaseModel]) -> str:
    lines = []
    for item in items:
        data = item.model_dump(mode='json')
        preview = data.get('text_preview') or data.get('text') or data.get('caption') or ''
        when = data.get('date') or ''
        lines.append(f"{data['ref']}\t{when}\t{preview}".rstrip())
    return '\n'.join(lines)


def render_short_chats(items: list[BaseModel]) -> str:
    lines = []
    for item in items:
        data = item.model_dump(mode='json')
        label = data.get('title') or data.get('username') or data.get('first_name') or ''
        lines.append(f"{data['ref']}\t{data['type']}\t{label}".rstrip())
    return '\n'.join(lines)


def render_auto(value: Any, fmt: str) -> str:
    if fmt == 'json':
        return render_json(value)
    if fmt == 'yaml':
        return render_yaml(value)
    if isinstance(value, list) and value:
        first = value[0]
        if hasattr(first, 'text_preview'):
            return render_short_messages(value)
        if hasattr(first, 'chat_id'):
            return render_short_chats(value)
    if isinstance(value, list):
        return '\n'.join(str(item) for item in value)
    if isinstance(value, BaseModel):
        return render_json(value) if fmt in {'table', 'short'} else render_auto(value, fmt)
    return str(value)
