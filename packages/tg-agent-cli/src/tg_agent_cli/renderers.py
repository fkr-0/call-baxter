from __future__ import annotations

import json
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
from typing import Any, cast

import yaml
from pydantic import BaseModel


def _normalize(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode='json')
    if is_dataclass(value) and not isinstance(value, type):
        return _normalize(asdict(cast(Any, value)))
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
    return yaml.safe_dump(_normalize(value), allow_unicode=True, sort_keys=False)


def render_short_messages(items: list[BaseModel]) -> str:
    lines = []
    for item in items:
        data = item.model_dump(mode='json')
        preview = data.get('text_preview') or data.get('text') or data.get('caption') or ''
        when = data.get('date') or ''
        lines.append(f"{data.get('ref', '')}\t{when}\t{preview}".rstrip())
    return '\n'.join(lines)


def render_short_chats(items: list[BaseModel]) -> str:
    lines = []
    for item in items:
        data = item.model_dump(mode='json')
        label = data.get('title') or data.get('username') or data.get('first_name') or ''
        lines.append(f"{data.get('ref', '')}\t{data.get('type', '')}\t{label}".rstrip())
    return '\n'.join(lines)


def _ago(dt: datetime | None) -> str:
    if dt is None:
        return 'never'
    now = datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    delta = now - dt
    seconds = int(delta.total_seconds())
    if seconds < 0:
        return 'just now'
    if seconds < 60:
        return f'{seconds}s ago'
    minutes = seconds // 60
    if minutes < 60:
        return f'{minutes}m ago'
    hours = minutes // 60
    if hours < 24:
        return f'{hours}h {minutes % 60}m ago'
    days = hours // 24
    return f'{days}d {hours % 24}h ago'


def render_short_status(status: Any) -> str:
    from .domain.models import BotStatus
    if not isinstance(status, BotStatus):
        return render_json(status)

    lines: list[str] = []

    # Bot identity
    if status.me:
        lines.append(f'Bot: @{status.me.username or "?"} (id:{status.me.id})')
    lines.append(f'Mode: {status.mode}')
    if status.db_path:
        lines.append(f'DB:   {status.db_path}')

    # Webhook
    if status.webhook:
        if status.webhook.url:
            lines.append(f'Webhook: {status.webhook.url}')
            lines.append(f'  pending: {status.webhook.pending_update_count}')
            if status.webhook.last_error_message:
                lines.append(f'  error:   {status.webhook.last_error_message}')
        if status.webhook.allowed_updates:
            lines.append(f'  allowed: {", ".join(status.webhook.allowed_updates)}')

    # Ingested updates
    lines.append('')
    lines.append('--- Ingested Updates ---')
    total_updates = status.db_stats.get('updates', 0)
    if total_updates == 0:
        lines.append('  (none)')
    else:
        type_w = max((len(t.update_type) for t in status.updates_by_type), default=0)
        for t in status.updates_by_type:
            lines.append(f'  {t.update_type:<{type_w}}  {t.count:>6}')
        lines.append(f'  {"total":<{type_w}}  {total_updates:>6}')

    # Latest update
    if status.latest_update:
        lu = status.latest_update
        chat_label = lu.chat_title or (str(lu.chat_id) if lu.chat_id else '?')
        lines.append(f'  latest: id={lu.update_id} type={lu.update_type} chat={chat_label} ({_ago(lu.received_at)})')

    # Active chats
    if status.active_chats:
        lines.append('')
        lines.append('--- Active Chats ---')
        for chat in status.active_chats:
            label = chat.title or chat.username or str(chat.chat_id)
            lines.append(f'  {chat.type:<12} {label:<30} {chat.update_count:>4} updates  (seen {_ago(chat.last_seen_at)})')

    # Polling
    if status.polling:
        p = status.polling
        lines.append('')
        lines.append('--- Polling ---')
        lines.append(f'  runs:     {p.total_runs} total, {p.successful_runs} ok, {p.failed_runs} failed')
        lines.append(f'  ingested: {p.updates_ingested} updates across all runs')
        lines.append(f'  last run: {_ago(p.last_run_at)}')

    # DB row counts
    lines.append('')
    lines.append('--- DB Tables ---')
    for key in ('messages', 'chats', 'users', 'media', 'callbacks', 'actions'):
        count = status.db_stats.get(key, 0)
        lines.append(f'  {key:<16} {count:>6}')

    return '\n'.join(lines)


def render_auto(value: Any, fmt: str) -> str:
    if fmt == 'json':
        return render_json(value)
    if fmt == 'yaml':
        return render_yaml(value)
    from .domain.models import BotStatus
    if isinstance(value, BotStatus):
        return render_short_status(value)
    if isinstance(value, list) and value:
        first = value[0]
        if hasattr(first, 'text_preview'):
            return render_short_messages(value)
        if hasattr(first, 'chat_id'):
            return render_short_chats(value)
    if isinstance(value, list):
        return '\n'.join(str(item) for item in value)
    if isinstance(value, BaseModel):
        return render_json(value)
    return str(value)
