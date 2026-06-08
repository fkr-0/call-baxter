from __future__ import annotations

from typing import Any

from .models import ActionResult, EventEnvelope


def render_payload(value: Any, event: EventEnvelope, result: ActionResult | None = None) -> Any:
    if isinstance(value, str):
        exact = _render_exact(value, event, result)
        if exact is not None:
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
    for attr_key, attr_val in event.attrs.items():
        if value == f'{{{{ event.attrs.{attr_key} }}}}':
            return attr_val
    if result is not None:
        if value == '{{ result.code }}':
            return result.code
        if value == '{{ result.message }}':
            return result.message or ''
        for key, val in result.outputs.items():
            if value == f'{{{{ result.outputs.{key} }}}}':
                return val
    return None


def _render_string(value: str, event: EventEnvelope, result: ActionResult | None) -> str:
    out = value
    replacements = {
        '{{ event.kind }}': event.kind,
        '{{ event.source }}': event.source,
        '{{ event.subject_ref }}': event.subject_ref or '',
    }
    for key, repl in replacements.items():
        out = out.replace(key, str(repl))
    for attr_key, attr_val in event.attrs.items():
        out = out.replace(f'{{{{ event.attrs.{attr_key} }}}}', str(attr_val))
    if result is not None:
        out = out.replace('{{ result.code }}', result.code)
        out = out.replace('{{ result.message }}', result.message or '')
        for key, val in result.outputs.items():
            out = out.replace(f'{{{{ result.outputs.{key} }}}}', str(val))
    return out
