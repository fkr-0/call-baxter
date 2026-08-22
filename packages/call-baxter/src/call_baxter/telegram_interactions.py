from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Literal


CALLBACK_DATA_MAX_BYTES = 64
_CALLBACK_PREFIX = 'cbx1'
_TOKEN_RE = re.compile(r'^[A-Za-z0-9_.~-]+$')
_MAX_TIMEOUT_SECONDS = 30 * 24 * 60 * 60
_MAX_TELEGRAM_TEXT_CHARS = 4096

InteractionKind = Literal['decision', 'confirmation']
ProgressStatus = Literal['pending', 'running', 'complete', 'failed']


@dataclass(frozen=True)
class InteractionCallback:
    kind: InteractionKind
    correlation_id: str
    action: str
    source: str


@dataclass(frozen=True)
class StructuredInteraction:
    text: str
    reply_markup: str
    metadata: dict[str, Any]


def build_callback_data(
    *,
    kind: InteractionKind,
    correlation_id: str,
    action: str,
    source: str,
) -> str:
    kind_code = {'decision': 'd', 'confirmation': 'c'}[kind]
    parts = [
        _CALLBACK_PREFIX,
        kind_code,
        _validate_token('correlation_id', correlation_id),
        _validate_token('action', action),
        _validate_token('source', source),
    ]
    payload = '|'.join(parts)
    size = len(payload.encode('utf-8'))
    if size > CALLBACK_DATA_MAX_BYTES:
        raise ValueError(
            f'callback payload is {size} bytes; Telegram allows at most {CALLBACK_DATA_MAX_BYTES}'
        )
    return payload


def parse_callback_data(payload: str) -> InteractionCallback:
    if not isinstance(payload, str) or not payload:
        raise ValueError('callback payload must be a non-empty string')
    if len(payload.encode('utf-8')) > CALLBACK_DATA_MAX_BYTES:
        raise ValueError('callback payload exceeds Telegram callback_data size limit')
    parts = payload.split('|')
    if len(parts) != 5 or parts[0] != _CALLBACK_PREFIX:
        raise ValueError('not a Call Baxter structured callback payload')
    kind_map: dict[str, InteractionKind] = {'d': 'decision', 'c': 'confirmation'}
    if parts[1] not in kind_map:
        raise ValueError('unsupported structured callback kind')
    return InteractionCallback(
        kind=kind_map[parts[1]],
        correlation_id=_validate_token('correlation_id', parts[2]),
        action=_validate_token('action', parts[3]),
        source=_validate_token('source', parts[4]),
    )


def build_decision_request(
    *,
    text: str,
    correlation_id: str,
    source: str,
    options: list[dict[str, Any]],
    timeout_seconds: int | None = None,
    default_action: str | None = None,
) -> StructuredInteraction:
    prompt = _validate_message_text('text', text)
    normalized_options = _validate_options(options)
    actions = [action for _, action in normalized_options]
    if default_action is not None:
        _validate_token('default_action', default_action)
        if default_action not in actions:
            raise ValueError('default_action must match one of the decision option actions')
    timeout = _validate_timeout(timeout_seconds)
    rows = [
        [
            {
                'text': label,
                'callback_data': build_callback_data(
                    kind='decision',
                    correlation_id=correlation_id,
                    action=action,
                    source=source,
                ),
            }
        ]
        for label, action in normalized_options
    ]
    return StructuredInteraction(
        text=prompt,
        reply_markup=_json_markup(rows),
        metadata={
            'kind': 'decision',
            'correlation_id': correlation_id,
            'source': source,
            'timeout_seconds': timeout,
            'default_action': default_action,
            'actions': actions,
        },
    )


def build_confirmation_request(
    *,
    text: str,
    correlation_id: str,
    source: str,
    timeout_seconds: int | None = None,
    default_action: str | None = None,
    approve_label: str = 'Approve',
    reject_label: str = 'Reject',
) -> StructuredInteraction:
    prompt = _validate_message_text('text', text)
    timeout = _validate_timeout(timeout_seconds)
    if default_action is not None and default_action not in {'approve', 'reject'}:
        raise ValueError("confirmation default_action must be 'approve' or 'reject'")
    labels = [
        _validate_button_label('approve_label', approve_label),
        _validate_button_label('reject_label', reject_label),
    ]
    rows = [
        [
            {
                'text': label,
                'callback_data': build_callback_data(
                    kind='confirmation',
                    correlation_id=correlation_id,
                    action=action,
                    source=source,
                ),
            }
            for label, action in zip(labels, ('approve', 'reject'), strict=True)
        ]
    ]
    return StructuredInteraction(
        text=prompt,
        reply_markup=_json_markup(rows),
        metadata={
            'kind': 'confirmation',
            'correlation_id': correlation_id,
            'source': source,
            'timeout_seconds': timeout,
            'default_action': default_action,
            'actions': ['approve', 'reject'],
        },
    )


def render_progress_message(
    *,
    title: str,
    phases: list[Any],
    current_phase: int,
    status: ProgressStatus = 'running',
    detail: str | None = None,
) -> str:
    clean_title = _validate_single_line('title', title, max_chars=80)
    clean_phases = _validate_phases(phases)
    if isinstance(current_phase, bool) or not isinstance(current_phase, int):
        raise ValueError('current_phase must be an integer')
    if status not in {'pending', 'running', 'complete', 'failed'}:
        raise ValueError('status must be pending, running, complete, or failed')
    total = len(clean_phases)
    if status == 'pending' and current_phase != 0:
        raise ValueError('pending progress must use current_phase=0')
    if status in {'running', 'failed'} and not 1 <= current_phase <= total:
        raise ValueError(f'{status} progress current_phase must be between 1 and {total}')
    if status == 'complete' and current_phase != total:
        raise ValueError('complete progress must use the final phase number')

    parts: list[str] = []
    for index, phase in enumerate(clean_phases, start=1):
        if status == 'complete' or index < current_phase:
            marker = '✓'
        elif index == current_phase and status == 'running':
            marker = '▶'
        elif index == current_phase and status == 'failed':
            marker = '✗'
        else:
            marker = '○'
        parts.append(f'{marker} {phase}')

    text = f'{clean_title} [{current_phase}/{total}] {status}\n' + ' · '.join(parts)
    if detail is not None:
        text += '\n' + _validate_single_line('detail', detail, max_chars=240)
    if len(text) > _MAX_TELEGRAM_TEXT_CHARS:
        raise ValueError('rendered progress message exceeds Telegram text limit')
    return text


def _validate_options(options: list[dict[str, Any]]) -> list[tuple[str, str]]:
    if not isinstance(options, list) or not options:
        raise ValueError('options must be a non-empty list')
    if len(options) > 12:
        raise ValueError('options may contain at most 12 buttons')
    normalized: list[tuple[str, str]] = []
    seen_actions: set[str] = set()
    for index, option in enumerate(options):
        if not isinstance(option, dict):
            raise ValueError(f'options[{index}] must be an object')
        unexpected = set(option) - {'label', 'action'}
        missing = {'label', 'action'} - set(option)
        if missing:
            raise ValueError(f'options[{index}] is missing: {", ".join(sorted(missing))}')
        if unexpected:
            raise ValueError(f'options[{index}] has unsupported keys: {", ".join(sorted(unexpected))}')
        label = _validate_button_label(f'options[{index}].label', option['label'])
        action = _validate_token(f'options[{index}].action', option['action'])
        if action in seen_actions:
            raise ValueError(f'duplicate decision action: {action}')
        seen_actions.add(action)
        normalized.append((label, action))
    return normalized


def _validate_phases(phases: list[Any]) -> list[str]:
    if not isinstance(phases, list) or not phases:
        raise ValueError('phases must be a non-empty list')
    if len(phases) > 20:
        raise ValueError('phases may contain at most 20 entries')
    result = [
        _validate_single_line(f'phases[{index}]', phase, max_chars=40)
        for index, phase in enumerate(phases)
    ]
    if len(set(result)) != len(result):
        raise ValueError('phase labels must be unique')
    return result


def _validate_button_label(name: str, value: Any) -> str:
    return _validate_single_line(name, value, max_chars=64)


def _validate_message_text(name: str, value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'{name} must be a non-empty string')
    if len(value) > _MAX_TELEGRAM_TEXT_CHARS:
        raise ValueError(f'{name} exceeds Telegram text limit')
    return value


def _validate_single_line(name: str, value: Any, *, max_chars: int) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'{name} must be a non-empty string')
    if '\n' in value or '\r' in value:
        raise ValueError(f'{name} must be a single line')
    if len(value) > max_chars:
        raise ValueError(f'{name} must be at most {max_chars} characters')
    return value


def _validate_token(name: str, value: Any) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f'{name} must be a non-empty string')
    if not _TOKEN_RE.fullmatch(value):
        raise ValueError(f'{name} must contain only ASCII letters, digits, dot, underscore, tilde, or dash')
    return value


def _validate_timeout(value: int | None) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError('timeout_seconds must be an integer')
    if not 1 <= value <= _MAX_TIMEOUT_SECONDS:
        raise ValueError(f'timeout_seconds must be between 1 and {_MAX_TIMEOUT_SECONDS}')
    return value


def _json_markup(rows: list[list[dict[str, str]]]) -> str:
    return json.dumps({'inline_keyboard': rows}, ensure_ascii=False, separators=(',', ':'), sort_keys=True)
