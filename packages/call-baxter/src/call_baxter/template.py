from __future__ import annotations

import re
from typing import Any, Callable

from .models import ActionResult, EventEnvelope

_TEMPLATE_PATTERN = re.compile(r'\{\{\s*([^}]+?)\s*\}\}')
_UNRESOLVED = object()


def _resolve_path(value: Any, path: str) -> Any:
    current = value
    for part in path.split('.'):
        if isinstance(current, dict) and part in current:
            current = current[part]
            continue
        if isinstance(current, list) and part.isdigit():
            index = int(part)
            if 0 <= index < len(current):
                current = current[index]
                continue
        return _UNRESOLVED
    return current


def _resolve_expression(
    key: str,
    event: EventEnvelope,
    result: ActionResult | None,
    variables: dict[str, Any] | None,
    variable_resolver: Callable[[str], Any] | None = None,
) -> Any:
    if key == 'event.kind':
        return event.kind
    if key == 'event.source':
        return event.source
    if key == 'event.subject_ref':
        return event.subject_ref or ''
    if key.startswith('event.attrs.'):
        return _resolve_path(event.attrs, key[len('event.attrs.'):])
    if result is not None:
        if key == 'result.code':
            return result.code
        if key == 'result.message':
            return result.message or ''
        if key.startswith('result.outputs.'):
            return _resolve_path(result.outputs, key[len('result.outputs.'):])
    if key.startswith('vars.'):
        path = key[len('vars.'):]
        root, _, rest = path.partition('.')
        if variable_resolver is not None:
            resolved = variable_resolver(root)
        elif variables is not None and root in variables:
            resolved = variables[root]
        else:
            return _UNRESOLVED
        if rest:
            return _resolve_path(resolved, rest)
        return resolved
    return _UNRESOLVED


def _render_value(
    value: Any,
    event: EventEnvelope,
    result: ActionResult | None,
    variables: dict[str, Any] | None,
    *,
    strict: bool,
    variable_resolver: Callable[[str], Any] | None = None,
) -> Any:
    if isinstance(value, str):
        exact_match = _TEMPLATE_PATTERN.fullmatch(value)
        if exact_match is not None:
            key = exact_match.group(1).strip()
            exact = _resolve_expression(key, event, result, variables, variable_resolver)
            if exact is not _UNRESOLVED:
                return exact
            if strict or key.startswith('vars.'):
                raise ValueError(f'unresolved template expression: {key}')
            if key.startswith('event.attrs.') or (
                result is not None and key.startswith('result.outputs.')
            ):
                return None

        def _replace(match: re.Match[str]) -> str:
            key = match.group(1).strip()
            resolved = _resolve_expression(key, event, result, variables, variable_resolver)
            if resolved is _UNRESOLVED:
                if strict or key.startswith('vars.'):
                    raise ValueError(f'unresolved template expression: {key}')
                return match.group(0)
            return str(resolved)

        return _TEMPLATE_PATTERN.sub(_replace, value)
    if isinstance(value, list):
        return [
            _render_value(
                item,
                event,
                result,
                variables,
                strict=strict,
                variable_resolver=variable_resolver,
            )
            for item in value
        ]
    if isinstance(value, dict):
        return {
            key: _render_value(
                item,
                event,
                result,
                variables,
                strict=strict,
                variable_resolver=variable_resolver,
            )
            for key, item in value.items()
        }
    return value


def render_payload(
    value: Any,
    event: EventEnvelope,
    result: ActionResult | None = None,
    variables: dict[str, Any] | None = None,
) -> Any:
    """Render action payload templates while preserving legacy unresolved event/result text."""
    return _render_value(value, event, result, variables, strict=False)


def render_rule_variables(definitions: dict[str, Any], event: EventEnvelope) -> dict[str, Any]:
    """Resolve one rule's variables exactly once, failing closed on unresolved values."""
    resolved: dict[str, Any] = {}
    resolving: list[str] = []

    def resolve_variable(name: str) -> Any:
        if name in resolved:
            return resolved[name]
        if name not in definitions:
            return _UNRESOLVED
        if name in resolving:
            cycle = ' -> '.join([*resolving, name])
            raise ValueError(f'recursive rule variable: {cycle}')
        resolving.append(name)
        try:
            value = _render_value(
                definitions[name],
                event,
                None,
                None,
                strict=True,
                variable_resolver=resolve_variable,
            )
        except ValueError as exc:
            raise ValueError(f'rule variable {name!r}: {exc}') from exc
        finally:
            resolving.pop()
        resolved[name] = value
        return value

    for name in sorted(definitions):
        resolve_variable(name)
    return resolved
