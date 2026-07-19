from __future__ import annotations

import re
from typing import Any

from .models import ActionResult, EventEnvelope

_TEMPLATE_PATTERN = re.compile(r'\{\{\s*([^}]+?)\s*\}\}')
_UNRESOLVED = object()


def render_payload(value: Any, event: EventEnvelope, result: ActionResult | None = None) -> Any:
    if isinstance(value, str):
        exact = _render_exact(value, event, result)
        if exact is not _UNRESOLVED:
            return exact
        return _render_string(value, event, result)
    if isinstance(value, list):
        return [render_payload(item, event, result) for item in value]
    if isinstance(value, dict):
        return {key: render_payload(item, event, result) for key, item in value.items()}
    return value


def _render_exact(value: str, event: EventEnvelope, result: ActionResult | None) -> Any:
    if value == '{{ event.kind }}':
        return event.kind
    if value == '{{ event.source }}':
        return event.source
    if value == '{{ event.subject_ref }}':
        return event.subject_ref or ''
    exact_match = _TEMPLATE_PATTERN.fullmatch(value)
    if exact_match is not None:
        key = exact_match.group(1).strip()
        if key.startswith('event.attrs.'):
            return event.attrs.get(key[len('event.attrs.'):])
    if result is not None:
        if value == '{{ result.code }}':
            return result.code
        if value == '{{ result.message }}':
            return result.message or ''
        if exact_match is not None:
            key = exact_match.group(1).strip()
            if key.startswith('result.outputs.'):
                return result.outputs.get(key[len('result.outputs.'):])
    return _UNRESOLVED


def _render_string(value: str, event: EventEnvelope, result: ActionResult | None) -> str:
    def _replace(match: re.Match[str]) -> str:
        key = match.group(1).strip()
        if key == 'event.kind':
            return str(event.kind)
        if key == 'event.source':
            return str(event.source)
        if key == 'event.subject_ref':
            return str(event.subject_ref or '')
        if key.startswith('event.attrs.'):
            attr_key = key[len('event.attrs.'):]
            return str(event.attrs.get(attr_key, match.group(0)))
        if result is not None:
            if key == 'result.code':
                return result.code
            if key == 'result.message':
                return str(result.message or '')
            if key.startswith('result.outputs.'):
                out_key = key[len('result.outputs.'):]
                return str(result.outputs.get(out_key, match.group(0)))
        return match.group(0)

    return _TEMPLATE_PATTERN.sub(_replace, value)
