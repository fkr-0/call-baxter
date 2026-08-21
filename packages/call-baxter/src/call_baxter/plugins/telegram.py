from __future__ import annotations

import importlib
from typing import Any

from ..context import ContextFieldSpec, ContextSpec
from ..models import (
    ActionDefinition,
    ActionInvocation,
    ActionResult,
    EventDefinition,
    EventEnvelope,
    IngressDefinition,
    PollerDefinition,
)
from ..registry import Registry


def register(registry: Registry, config: dict[str, Any] | None = None) -> None:
    cfg = config or {}
    for definition in _event_definitions():
        registry.add_event_type(definition)
    registry.add_action_type(_send_message_definition(), executor=_make_send_message_executor(cfg))
    registry.add_action_type(_edit_message_definition(), executor=_make_edit_message_executor(cfg))
    registry.add_action_type(_answer_callback_definition(), executor=_make_answer_callback_executor(cfg))
    registry.add_action_type(_persist_update_definition(), executor=_make_persist_update_executor(cfg))
    registry.add_ingress(
        IngressDefinition(name='telegram.update', description='Handle a raw Telegram update from webhook-style ingress'),
        _make_ingress_handler(cfg),
    )
    registry.add_poller(
        PollerDefinition(name='telegram.updates', description='Poll Telegram Bot API for updates and emit normalized events'),
        _make_poller_handler(cfg),
    )


def _event_definitions() -> list[EventDefinition]:
    return [
        EventDefinition(
            kind='telegram.message.new',
            description='A Telegram message update was normalized into an event envelope',
            yields=_same_as_message(),
        ),
        EventDefinition(
            kind='telegram.message.edited',
            description='An edited Telegram message update was normalized into an event envelope',
            yields=_same_as_message(),
        ),
        EventDefinition(
            kind='telegram.channel_post.new',
            description='A channel post update was normalized into an event envelope',
            yields=_same_as_message(),
        ),
        EventDefinition(
            kind='telegram.channel_post.edited',
            description='An edited channel post update was normalized into an event envelope',
            yields=_same_as_message(),
        ),
        EventDefinition(
            kind='telegram.business_message.new',
            description='A business message update was normalized into an event envelope',
            yields=_same_as_message(),
        ),
        EventDefinition(
            kind='telegram.business_message.edited',
            description='An edited business message update was normalized into an event envelope',
            yields=_same_as_message(),
        ),
        EventDefinition(
            kind='telegram.callback_query.new',
            description='A Telegram callback query update was normalized into an event envelope',
            yields=ContextSpec(
                required=[
                    ContextFieldSpec(name='callback_query_id', type='string', description='Callback query id'),
                    ContextFieldSpec(name='callback_ref', type='string', description='Callback query ref'),
                    ContextFieldSpec(name='data', type='string', description='Callback payload data'),
                    ContextFieldSpec(name='raw_update', type='object', description='Original update payload'),
                ],
                optional=[
                    ContextFieldSpec(name='from_user_id', type='integer', description='Callback user id'),
                    ContextFieldSpec(name='chat_id', type='integer', description='Origin chat id'),
                    ContextFieldSpec(name='chat_ref', type='string', description='Origin chat ref'),
                    ContextFieldSpec(name='message_id', type='integer', description='Origin message id'),
                    ContextFieldSpec(name='message_ref', type='string', description='Origin message ref'),
                ],
            ),
        ),
        EventDefinition(
            kind='telegram.media.present',
            description='A Telegram message contains media that may need projection/download policy',
            yields=ContextSpec(
                required=[
                    ContextFieldSpec(name='chat_id', type='integer', description='Telegram chat id'),
                    ContextFieldSpec(name='chat_ref', type='string', description='Telegram chat ref'),
                    ContextFieldSpec(name='message_id', type='integer', description='Telegram message id'),
                    ContextFieldSpec(name='message_ref', type='string', description='Telegram message ref'),
                    ContextFieldSpec(name='media_kind', type='string', description='Telegram media kind'),
                    ContextFieldSpec(name='raw_update', type='object', description='Original update payload'),
                ],
                optional=[
                    ContextFieldSpec(name='telegram_file_id', type='string', description='Telegram file id'),
                    ContextFieldSpec(name='telegram_file_unique_id', type='string', description='Telegram file unique id'),
                    ContextFieldSpec(name='file_name', type='string', description='Telegram file name'),
                    ContextFieldSpec(name='mime_type', type='string', description='Telegram mime type'),
                    ContextFieldSpec(name='size_bytes', type='integer', description='Telegram file size'),
                ],
            ),
        ),
        EventDefinition(
            kind='telegram.message.reaction',
            description='A Telegram message reaction update was normalized into an event envelope',
            yields=ContextSpec(
                required=[
                    ContextFieldSpec(name='chat_id', type='integer', description='Telegram chat id'),
                    ContextFieldSpec(name='chat_ref', type='string', description='Telegram chat ref'),
                    ContextFieldSpec(name='message_id', type='integer', description='Telegram message id'),
                    ContextFieldSpec(name='message_ref', type='string', description='Telegram message ref'),
                    ContextFieldSpec(name='old_reaction', type='array', description='Previous reactions'),
                    ContextFieldSpec(name='new_reaction', type='array', description='Current reactions'),
                    ContextFieldSpec(name='raw_update', type='object', description='Original update payload'),
                ],
                optional=[ContextFieldSpec(name='actor_user_id', type='integer', description='Reacting user id')],
            ),
        ),
    ]


def _same_as_message() -> ContextSpec:
    return ContextSpec(
        required=[
            ContextFieldSpec(name='chat_id', type='integer', description='Telegram chat id'),
            ContextFieldSpec(name='chat_ref', type='string', description='Telegram chat ref'),
            ContextFieldSpec(name='message_id', type='integer', description='Telegram message id'),
            ContextFieldSpec(name='message_ref', type='string', description='Telegram message ref'),
            ContextFieldSpec(name='text', type='string', description='Message text'),
            ContextFieldSpec(name='has_media', type='boolean', description='Whether the message carries media'),
            ContextFieldSpec(name='media_kinds', type='array', description='Detected media kinds'),
            ContextFieldSpec(name='raw_update', type='object', description='Original update payload'),
        ],
        optional=[
            ContextFieldSpec(name='caption', type='string', description='Message caption'),
            ContextFieldSpec(name='from_user_id', type='integer', description='Sender user id'),
            ContextFieldSpec(name='from_is_bot', type='boolean', description='Whether sender is a bot'),
            ContextFieldSpec(name='chat_type', type='string', description='Telegram chat type'),
        ],
    )


def _send_message_definition() -> ActionDefinition:
    return ActionDefinition(
        kind='telegram.send_message',
        description='Send a message through Telegram Bot API or a host-specific adapter',
        expects=ContextSpec(
            required=[
                ContextFieldSpec(name='chat_id', type='integer', description='Target chat id'),
                ContextFieldSpec(name='text', type='string', description='Message text'),
            ],
            optional=[
                ContextFieldSpec(name='reply_to_message_id', type='integer', description='Optional reply target'),
                ContextFieldSpec(name='reply_markup', type='object', description='InlineKeyboardMarkup or ReplyKeyboardMarkup object'),
            ],
        ),
    )


def _answer_callback_definition() -> ActionDefinition:
    return ActionDefinition(
        kind='telegram.answer_callback_query',
        description='Answer a Telegram callback query',
        expects=ContextSpec(
            required=[ContextFieldSpec(name='callback_query_id', type='string', description='Callback id')],
            optional=[
                ContextFieldSpec(name='text', type='string', description='Optional answer text'),
                ContextFieldSpec(name='show_alert', type='boolean', description='Show as alert'),
            ],
        ),
    )


def _edit_message_definition() -> ActionDefinition:
    return ActionDefinition(
        kind='telegram.edit_message_text',
        description='Edit a bot-authored Telegram message in place',
        expects=ContextSpec(
            required=[
                ContextFieldSpec(name='chat_id', type='integer', description='Target chat id'),
                ContextFieldSpec(name='message_id', type='integer', description='Target message id'),
                ContextFieldSpec(name='text', type='string', description='Replacement message text'),
            ],
            optional=[
                ContextFieldSpec(name='reply_markup', type='string', description='JSON-encoded InlineKeyboardMarkup'),
            ],
        ),
    )


def _persist_update_definition() -> ActionDefinition:
    return ActionDefinition(
        kind='telegram.persist_update',
        description='Persist the Telegram update into the tg CLI projection database',
        expects=ContextSpec(
            required=[
                ContextFieldSpec(name='database_url', type='string', description='Projection database path'),
                ContextFieldSpec(name='update', type='object', description='Raw Telegram update payload'),
            ],
            optional=[
                ContextFieldSpec(name='bot_ref', type='string', description='Projection bot ref'),
                ContextFieldSpec(name='source', type='string', description='Projection source label'),
                ContextFieldSpec(name='bot_token', type='string', description='Optional Telegram bot token'),
                ContextFieldSpec(name='api_base', type='string', description='Optional Telegram API base URL'),
                ContextFieldSpec(name='media_storage_mode', type='string', description='Media persistence mode: skip|file|blob'),
                ContextFieldSpec(name='media_base_dir', type='string', description='Base directory for downloaded media'),
            ],
        ),
    )


def _make_ingress_handler(config: dict[str, Any]):
    def handler(payload: dict[str, Any]) -> list[EventEnvelope]:
        return _project_and_build_events(payload, config, source=str(config.get('event_source', 'telegram')))

    return handler


def _make_poller_handler(config: dict[str, Any]):
    def handler(poller_config: dict[str, Any]) -> list[EventEnvelope]:
        merged = {**config, **(poller_config or {})}
        api = _build_api(merged)
        try:
            limit = int(merged.get('limit', 100))
            timeout = int(merged.get('timeout', 0))
            allowed_updates = merged.get('allowed_updates')
            if isinstance(allowed_updates, str):
                allowed_updates = [item.strip() for item in allowed_updates.split(',') if item.strip()]
            offset = merged.get('offset')
            projection_db = merged.get('projection_database_url') or merged.get('database_url') or merged.get('tg_database_url')
            if offset is None and projection_db:
                offset = _tg_bridge().projection_max_update_id(projection_db)
                if offset is not None:
                    offset += 1
            updates = api.get_updates(offset=offset, limit=limit, timeout=timeout, allowed_updates=allowed_updates)
            items: list[EventEnvelope] = []
            for update in updates:
                items.extend(
                    _project_and_build_events(
                        update,
                        merged,
                        source=str(merged.get('event_source', 'telegram')),
                        api=api,
                    )
                )
            return items
        finally:
            _close_api(api)

    return handler


def _project_and_build_events(
    update: dict[str, Any],
    config: dict[str, Any],
    *,
    source: str,
    api: Any | None = None,
) -> list[EventEnvelope]:
    bridge = _tg_bridge()
    projection_db = config.get('projection_database_url') or config.get('database_url') or config.get('tg_database_url')
    if projection_db:
        projection_api = api
        owns_api = False
        if projection_api is None:
            try:
                if config.get('api_factory') or config.get('bot_token'):
                    projection_api = _build_api(config)
                    owns_api = True
            except ValueError:
                projection_api = None
        try:
            bridge.persist_update_to_projection(
                projection_db,
                update=update,
                bot_ref=str(config.get('projection_bot_ref', 'bot:main')),
                source=str(config.get('projection_source', source)),
                bot_token=config.get('bot_token'),
                api_base=str(config.get('api_base', 'https://api.telegram.org')),
                media_storage_mode=str(config.get('projection_media_storage_mode', config.get('media_storage_mode', 'file'))),
                media_base_dir=config.get('projection_media_base_dir', config.get('media_base_dir')),
                api=projection_api,
            )
        finally:
            if owns_api:
                _close_api(projection_api)
    return [EventEnvelope.model_validate(item) for item in bridge.build_cb_events(update, source=source)]


def _make_send_message_executor(config: dict[str, Any]):
    def executor(action: ActionInvocation, _runtime: object) -> ActionResult:
        api = _build_api(config)
        try:
            result = api.send_message(
                int(action.args['chat_id']),
                str(action.args['text']),
                reply_to_message_id=int(action.args['reply_to_message_id']) if action.args.get('reply_to_message_id') is not None else None,
                reply_markup=action.args.get('reply_markup'),
            )
            return ActionResult(ok=True, code='telegram.send_message', outputs={'payload': result})
        finally:
            _close_api(api)

    return executor


def _is_stale_callback_query_error(exc: Exception) -> bool:
    message = str(exc).casefold()
    return any(
        marker in message
        for marker in (
            'query is too old',
            'query id is invalid',
            'query_id_invalid',
        )
    )


def _make_edit_message_executor(config: dict[str, Any]):
    def executor(action: ActionInvocation, _runtime: object) -> ActionResult:
        api = _build_api(config)
        try:
            try:
                result = api.edit_message_text(
                    int(action.args['chat_id']),
                    int(action.args['message_id']),
                    str(action.args['text']),
                    reply_markup=action.args.get('reply_markup'),
                )
            except Exception as exc:
                # Repeated taps or a retried update can legitimately render the
                # same screen twice. Telegram rejects that as an API error even
                # though the desired state is already present.
                if 'message is not modified' in str(exc).lower():
                    return ActionResult(
                        ok=True,
                        code='telegram.edit_message_text.unchanged',
                        outputs={'unchanged': True},
                    )
                raise
            return ActionResult(
                ok=True,
                code='telegram.edit_message_text',
                outputs={'payload': result},
            )
        finally:
            _close_api(api)

    return executor


def _make_answer_callback_executor(config: dict[str, Any]):
    def executor(action: ActionInvocation, _runtime: object) -> ActionResult:
        api = _build_api(config)
        try:
            try:
                result = api.answer_callback_query(
                    str(action.args['callback_query_id']),
                    text=str(action.args['text']) if action.args.get('text') is not None else None,
                    show_alert=bool(action.args.get('show_alert', False)),
                )
            except Exception as exc:
                if _is_stale_callback_query_error(exc):
                    return ActionResult(
                        ok=True,
                        code='telegram.answer_callback_query.stale',
                        outputs={
                            'ignored': True,
                            'reason': 'stale_or_unknown_callback',
                        },
                    )
                raise
            return ActionResult(ok=True, code='telegram.answer_callback_query', outputs={'payload': result})
        finally:
            _close_api(api)

    return executor


def _make_persist_update_executor(config: dict[str, Any]):
    def executor(action: ActionInvocation, _runtime: object) -> ActionResult:
        bridge = _tg_bridge()
        args = {**config, **action.args}
        update = args.get('update')
        if not isinstance(update, dict):
            raise ValueError('telegram.persist_update requires an update object or a rendered event attr')
        database_url = args['database_url']
        api = None
        if args.get('api_factory') or args.get('bot_token'):
            try:
                api = _build_api(args)
            except ValueError:
                api = None
        try:
            update_ref = bridge.persist_update_to_projection(
                database_url,
                update=update,
                bot_ref=str(args.get('bot_ref', 'bot:main')),
                source=str(args.get('source', 'call-baxter')),
                bot_token=args.get('bot_token'),
                api_base=str(args.get('api_base', 'https://api.telegram.org')),
                media_storage_mode=str(args.get('media_storage_mode', 'file')),
                media_base_dir=args.get('media_base_dir'),
                api=api,
            )
            return ActionResult(ok=True, code='telegram.persist_update', outputs={'update_ref': update_ref, 'database_url': str(database_url)})
        finally:
            _close_api(api)

    return executor


def _build_api(config: dict[str, Any]):
    factory_path = config.get('api_factory')
    if factory_path:
        return _load_symbol(str(factory_path))()
    bot_token = config.get('bot_token')
    if not bot_token:
        raise ValueError('telegram plugin needs bot_token or api_factory for live actions/polling')
    client_module = importlib.import_module('tg_agent_cli.api.client')
    telegram_bot_api = client_module.TelegramBotApi
    return telegram_bot_api(str(bot_token), str(config.get('api_base', 'https://api.telegram.org')))


def _close_api(api: Any | None) -> None:
    close = getattr(api, 'close', None)
    if callable(close):
        close()


def _load_symbol(path: str):
    module_name, symbol = path.split(':', 1)
    mod = importlib.import_module(module_name)
    return getattr(mod, symbol)


def _tg_bridge():
    return importlib.import_module('tg_agent_cli.cb_bridge')
