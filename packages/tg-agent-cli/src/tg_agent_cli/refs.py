from __future__ import annotations

from dataclasses import dataclass

from .errors import RefError


@dataclass(frozen=True)
class ParsedRef:
    kind: str
    raw: str
    parts: tuple[int | str, ...]


def make_bot_ref(label: str = 'main') -> str:
    return f'bot:{label}'


def make_update_ref(update_id: int | str) -> str:
    return f'upd:{update_id}'


def make_chat_ref(chat_id: int) -> str:
    return f'chat:{chat_id}'


def make_message_ref(chat_id: int, message_id: int) -> str:
    return f'msg:{chat_id}/{message_id}'


def make_callback_ref(callback_query_id: str) -> str:
    return f'cbq:{callback_query_id}'


def make_user_ref(user_id: int) -> str:
    return f'user:{user_id}'


def make_action_ref(action_id: int | str) -> str:
    return f'act:{action_id}'


def make_media_ref(media_id: int | str) -> str:
    return f'media:{media_id}'


def parse_ref(raw: str) -> ParsedRef:
    if ':' not in raw:
        raise RefError(f'Unsupported ref: {raw}')
    kind, rest = raw.split(':', 1)
    if kind in {'bot', 'cbq'}:
        return ParsedRef(kind=kind, raw=raw, parts=(rest,))
    if kind in {'upd', 'act', 'media'}:
        try:
            return ParsedRef(kind=kind, raw=raw, parts=(int(rest),))
        except ValueError:
            return ParsedRef(kind=kind, raw=raw, parts=(rest,))
    if kind in {'chat', 'user'}:
        return ParsedRef(kind=kind, raw=raw, parts=(int(rest),))
    if kind == 'msg':
        if '/' not in rest:
            raise RefError(f'Malformed msg ref (expected msg:<chat_id>/<message_id>): {raw}')
        chat_id, message_id = rest.split('/', 1)
        return ParsedRef(kind=kind, raw=raw, parts=(int(chat_id), int(message_id)))
    raise RefError(f'Unsupported ref: {raw}')
