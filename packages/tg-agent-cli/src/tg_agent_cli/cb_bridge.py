from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .api.client import TelegramBotApi
from .ingest.normalize import MESSAGE_KEYS, MediaPolicy, _extract_media_items, ingest_update, normalize_storage_mode
from .refs import make_callback_ref, make_chat_ref, make_message_ref
from .store.db import Database


MESSAGE_EVENT_KIND = {
    'message': 'telegram.message.new',
    'edited_message': 'telegram.message.edited',
    'channel_post': 'telegram.channel_post.new',
    'edited_channel_post': 'telegram.channel_post.edited',
    'business_message': 'telegram.business_message.new',
    'edited_business_message': 'telegram.business_message.edited',
}


def _parse_ts(value: Any) -> datetime:
    if isinstance(value, int):
        return datetime.fromtimestamp(value, tz=timezone.utc)
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace('Z', '+00:00'))
        except ValueError:
            pass
    return datetime.now(timezone.utc)


def detect_update_type(update: dict[str, Any]) -> str:
    for key in (
        *MESSAGE_KEYS,
        'callback_query',
        'message_reaction',
        'message_reaction_count',
        'chat_member',
        'my_chat_member',
    ):
        if key in update:
            return key
    return 'unknown'


def build_cb_events(update: dict[str, Any], *, source: str = 'telegram') -> list[dict[str, Any]]:
    update_id = update.get('update_id', 0)
    events: list[dict[str, Any]] = []

    message_key = next((key for key in MESSAGE_KEYS if key in update), None)
    if message_key is not None:
        message = update[message_key]
        chat = message.get('chat', {})
        sender = message.get('from', {})
        message_ref = make_message_ref(chat.get('id', 0), message.get('message_id', 0))
        events.append(
            {
                'source': source,
                'kind': MESSAGE_EVENT_KIND[message_key],
                'subject_ref': message_ref,
                'occurred_at': _parse_ts(message.get('edit_date') or message.get('date')),
                'attrs': _message_attrs(update, message, chat, sender, message_ref),
            }
        )
        for media in _extract_media_items(message):
            events.append(
                {
                    'source': source,
                    'kind': 'telegram.media.present',
                    'subject_ref': message_ref,
                    'occurred_at': _parse_ts(message.get('date')),
                    'attrs': {
                        'chat_id': int(chat.get('id', 0)),
                        'chat_ref': make_chat_ref(chat.get('id', 0)),
                        'message_id': int(message.get('message_id', 0)),
                        'message_ref': message_ref,
                        'media_kind': media.media_kind,
                        'telegram_file_id': media.telegram_file_id,
                        'telegram_file_unique_id': media.telegram_file_unique_id,
                        'file_name': media.file_name,
                        'mime_type': media.mime_type,
                        'size_bytes': media.size_bytes,
                        'raw_update': update,
                    },
                }
            )

    if 'callback_query' in update:
        cbq = update['callback_query']
        message = cbq.get('message') if isinstance(cbq.get('message'), dict) else None
        chat = message.get('chat', {}) if message else {}
        cbq_from = cbq.get('from', {})
        subject_ref = make_callback_ref(str(cbq.get('id', '')))
        attrs: dict[str, Any] = {
            'callback_query_id': str(cbq.get('id', '')),
            'callback_ref': subject_ref,
            'data': str(cbq.get('data', '')),
            'raw_update': update,
        }
        if cbq_from.get('id') is not None:
            attrs['from_user_id'] = int(cbq_from['id'])
        if chat.get('id') is not None:
            attrs['chat_id'] = int(chat['id'])
            attrs['chat_ref'] = make_chat_ref(chat['id'])
        if message and message.get('message_id') is not None:
            attrs['message_id'] = int(message['message_id'])
            if chat.get('id') is not None:
                attrs['message_ref'] = make_message_ref(chat['id'], message['message_id'])
        events.append(
            {
                'source': source,
                'kind': 'telegram.callback_query.new',
                'subject_ref': subject_ref,
                'occurred_at': datetime.now(timezone.utc),
                'attrs': attrs,
            }
        )
        if message is not None:
            synthetic = {'update_id': update_id, 'message': message}
            events.extend(build_cb_events(synthetic, source=source))

    if 'message_reaction' in update:
        reaction = update['message_reaction']
        chat = reaction.get('chat', {})
        message_ref = make_message_ref(chat.get('id', 0), reaction.get('message_id', 0))
        events.append(
            {
                'source': source,
                'kind': 'telegram.message.reaction',
                'subject_ref': message_ref,
                'occurred_at': _parse_ts(reaction.get('date')),
                'attrs': {
                    'chat_id': int(chat.get('id', 0)),
                    'chat_ref': make_chat_ref(chat.get('id', 0)),
                    'message_id': int(reaction.get('message_id', 0)),
                    'message_ref': message_ref,
                    'actor_user_id': int(reaction.get('user', {}).get('id', 0)) if isinstance(reaction.get('user'), dict) and reaction.get('user', {}).get('id') is not None else None,
                    'old_reaction': reaction.get('old_reaction', []),
                    'new_reaction': reaction.get('new_reaction', []),
                    'raw_update': update,
                },
            }
        )

    return events


def _message_attrs(update: dict[str, Any], message: dict[str, Any], chat: dict[str, Any], sender: dict[str, Any], message_ref: str) -> dict[str, Any]:
    attrs: dict[str, Any] = {
        'chat_id': int(chat.get('id', 0)),
        'chat_ref': make_chat_ref(chat.get('id', 0)),
        'message_id': int(message.get('message_id', 0)),
        'message_ref': message_ref,
        'text': str(message.get('text', '')),
        'chat_type': str(chat.get('type', 'unknown')),
        'has_media': bool(_extract_media_items(message)),
        'media_kinds': [item.media_kind for item in _extract_media_items(message)],
        'raw_update': update,
    }
    if message.get('caption') is not None:
        attrs['caption'] = str(message.get('caption'))
    sender_id = sender.get('id')
    if sender_id is not None:
        attrs['from_user_id'] = int(sender_id)
    if sender.get('is_bot') is not None:
        attrs['from_is_bot'] = bool(sender['is_bot'])
    return attrs


def persist_update_to_projection(
    database_url: str | Path,
    *,
    update: dict[str, Any],
    bot_ref: str = 'bot:main',
    source: str = 'cb',
    bot_token: str | None = None,
    api_base: str = 'https://api.telegram.org',
    media_storage_mode: str = 'file',
    media_base_dir: str | Path | None = None,
    api: TelegramBotApi | None = None,
) -> str:
    db = Database(database_url)
    db.init_schema()
    media_policy = MediaPolicy(
        storage_mode=normalize_storage_mode(media_storage_mode),
        base_dir=Path(media_base_dir) if media_base_dir else None,
    )
    live_api = api
    if live_api is None and bot_token:
        live_api = TelegramBotApi(bot_token, api_base)
    return ingest_update(
        db,
        bot_ref=bot_ref,
        source=source,
        update=update,
        api=live_api,
        media_policy=media_policy,
    )


def projection_max_update_id(database_url: str | Path) -> int | None:
    db = Database(database_url)
    db.init_schema()
    row = db.query_one('SELECT MAX(update_id) AS max_update_id FROM tg_updates')
    if row is None:
        return None
    value = row['max_update_id']
    return int(value) if value is not None else None
