from __future__ import annotations

import importlib
import logging
import re
from typing import Any, cast

from ..context import ContextFieldSpec, ContextSpec
from ..models import (
    ActionDefinition,
    ActionExecutionContract,
    ActionExecutorAuthorizationIdentity,
    ActionInvocation,
    ActionResult,
    EventDefinition,
    EventEnvelope,
    IngressDefinition,
    PollerDefinition,
)
from ..registry import Registry
from ..telegram_interactions import (
    ProgressStatus,
    build_confirmation_request,
    build_decision_request,
    parse_callback_data,
    render_progress_message,
)


_REMOTE_MUTATION_CONTRACT = ActionExecutionContract(
    replay_safety="non_idempotent",
    side_effect_scope="external",
    authorization_scope="runtime_external",
    idempotency="unsupported",
    retry_safety="unsafe",
)
_PROJECTION_CONTRACT = ActionExecutionContract(
    replay_safety="unknown",
    side_effect_scope="unknown",
    authorization_scope="runtime_external",
    idempotency="unknown",
    retry_safety="unknown",
)
_TELEGRAM_API_BASE = 'https://api.telegram.org'
_BOT_TOKEN_ID_PATTERN = re.compile(r'^(?P<bot_id>[1-9][0-9]*):[^\s:]+$')
_log = logging.getLogger(__name__)


def register(registry: Registry, config: dict[str, Any] | None = None) -> None:
    cfg = config or {}
    authorization_identity = _executor_authorization_identity(cfg)
    for definition in _event_definitions():
        registry.add_event_type(definition)
    remote_actions = (
        (_send_message_definition(), _make_send_message_executor(cfg)),
        (_send_photo_definition(), _make_send_photo_executor(cfg)),
        (_send_document_definition(), _make_send_document_executor(cfg)),
        (_set_message_reaction_definition(), _make_set_message_reaction_executor(cfg)),
        (_delete_message_definition(), _make_delete_message_executor(cfg)),
        (_pin_chat_message_definition(), _make_pin_chat_message_executor(cfg)),
        (_unpin_chat_message_definition(), _make_unpin_chat_message_executor(cfg)),
        (_edit_message_definition(), _make_edit_message_executor(cfg)),
        (_answer_callback_definition(), _make_answer_callback_executor(cfg)),
        (_decision_request_definition(), _make_decision_request_executor(cfg)),
        (_confirmation_request_definition(), _make_confirmation_request_executor(cfg)),
        (_send_progress_definition(), _make_send_progress_executor(cfg)),
        (_update_progress_definition(), _make_update_progress_executor(cfg)),
    )
    for remote_definition, executor in remote_actions:
        registry.add_action_type(
            remote_definition,
            execution_contract=_REMOTE_MUTATION_CONTRACT,
            executor_authorization_identity=authorization_identity,
            executor=executor,
        )
    # Projection may use per-invocation bot credentials and local storage details,
    # so a config-level Telegram bot identity would not truthfully bind every run.
    registry.add_action_type(
        _persist_update_definition(),
        execution_contract=_PROJECTION_CONTRACT,
        executor=_make_persist_update_executor(cfg),
    )
    registry.add_ingress(
        IngressDefinition(name='telegram.update', description='Handle a raw Telegram update from webhook-style ingress'),
        _make_ingress_handler(cfg),
    )
    registry.add_poller(
        PollerDefinition(name='telegram.updates', description='Poll Telegram Bot API for updates and emit normalized events'),
        _make_poller_handler(cfg),
    )


def _executor_authorization_identity(
    config: dict[str, Any],
) -> ActionExecutorAuthorizationIdentity | None:
    """Derive only the non-secret bot id actually selected by token auth."""
    if config.get('api_factory') is not None:
        return None
    api_base = str(config.get('api_base', _TELEGRAM_API_BASE)).rstrip('/')
    if api_base != _TELEGRAM_API_BASE:
        # A custom Telegram-compatible endpoint can represent a different
        # authorization realm. Do not infer a stable Telegram principal from
        # token syntax alone when the remote authority is not the canonical API.
        return None
    token = config.get('bot_token')
    if not isinstance(token, str):
        return None
    match = _BOT_TOKEN_ID_PATTERN.fullmatch(token)
    if match is None:
        return None
    return ActionExecutorAuthorizationIdentity(
        provider='telegram_bot',
        subject=match.group('bot_id'),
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
                    ContextFieldSpec(name='interaction_kind', type='string', description='Structured interaction kind'),
                    ContextFieldSpec(name='correlation_id', type='string', description='Structured interaction correlation id'),
                    ContextFieldSpec(name='interaction_action', type='string', description='Structured interaction callback action'),
                    ContextFieldSpec(name='interaction_source', type='string', description='Structured interaction source token'),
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
                ContextFieldSpec(name='reply_markup', type='json_object', description='InlineKeyboardMarkup or ReplyKeyboardMarkup object or JSON object string'),
            ],
        ),
    )


def _send_photo_definition() -> ActionDefinition:
    return ActionDefinition(
        kind='telegram.send_photo',
        description='Send a photo upload through the Telegram Bot API',
        expects=ContextSpec(
            required=[
                ContextFieldSpec(name='chat_id', type='integer', description='Target chat id'),
                ContextFieldSpec(name='filename', type='string', description='Photo filename'),
                ContextFieldSpec(name='data', type='string', description='Photo bytes encoded as a latin-1 string'),
            ],
            optional=[ContextFieldSpec(name='caption', type='string', description='Optional photo caption')],
        ),
    )


def _send_document_definition() -> ActionDefinition:
    return ActionDefinition(
        kind='telegram.send_document',
        description='Send a document upload through the Telegram Bot API',
        expects=ContextSpec(
            required=[
                ContextFieldSpec(name='chat_id', type='integer', description='Target chat id'),
                ContextFieldSpec(name='filename', type='string', description='Document filename'),
                ContextFieldSpec(name='data', type='string', description='Document bytes encoded as a latin-1 string'),
            ],
            optional=[ContextFieldSpec(name='caption', type='string', description='Optional document caption')],
        ),
    )


def _set_message_reaction_definition() -> ActionDefinition:
    return ActionDefinition(
        kind='telegram.set_message_reaction',
        description='Set an emoji reaction on a Telegram message',
        expects=ContextSpec(
            required=[
                ContextFieldSpec(name='chat_id', type='integer', description='Target chat id'),
                ContextFieldSpec(name='message_id', type='integer', description='Target message id'),
                ContextFieldSpec(name='emoji', type='string', description='Reaction emoji'),
            ],
            optional=[ContextFieldSpec(name='is_big', type='boolean', description='Use the large reaction animation')],
        ),
    )


def _delete_message_definition() -> ActionDefinition:
    return ActionDefinition(
        kind='telegram.delete_message',
        description='Delete a Telegram message when the bot has permission',
        expects=ContextSpec(
            required=[
                ContextFieldSpec(name='chat_id', type='integer', description='Target chat id'),
                ContextFieldSpec(name='message_id', type='integer', description='Target message id'),
            ],
            optional=[],
        ),
    )


def _pin_chat_message_definition() -> ActionDefinition:
    return ActionDefinition(
        kind='telegram.pin_chat_message',
        description='Pin a Telegram message in a chat when the bot has permission',
        expects=ContextSpec(
            required=[
                ContextFieldSpec(name='chat_id', type='integer', description='Target chat id'),
                ContextFieldSpec(name='message_id', type='integer', description='Target message id'),
            ],
            optional=[
                ContextFieldSpec(
                    name='disable_notification',
                    type='boolean',
                    description='Pin silently without notifying chat members',
                )
            ],
        ),
    )


def _unpin_chat_message_definition() -> ActionDefinition:
    return ActionDefinition(
        kind='telegram.unpin_chat_message',
        description='Unpin a Telegram message in a chat when the bot has permission',
        expects=ContextSpec(
            required=[
                ContextFieldSpec(name='chat_id', type='integer', description='Target chat id'),
                ContextFieldSpec(name='message_id', type='integer', description='Target message id'),
            ],
            optional=[],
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


def _decision_request_definition() -> ActionDefinition:
    return ActionDefinition(
        kind='telegram.request_decision',
        description='Send a deterministic structured operator decision request',
        expects=ContextSpec(
            required=[
                ContextFieldSpec(name='chat_id', type='integer', description='Target chat id'),
                ContextFieldSpec(name='text', type='string', description='Decision prompt'),
                ContextFieldSpec(name='correlation_id', type='string', description='Stable decision/correlation id'),
                ContextFieldSpec(name='source', type='string', description='Stable audit source token'),
                ContextFieldSpec(name='options', type='array', description='Decision buttons with label/action objects'),
            ],
            optional=[
                ContextFieldSpec(name='timeout_seconds', type='integer', description='Decision timeout metadata'),
                ContextFieldSpec(name='default_action', type='string', description='Action to use when the caller applies a timeout default'),
                ContextFieldSpec(name='reply_to_message_id', type='integer', description='Optional reply target'),
            ],
        ),
    )


def _confirmation_request_definition() -> ActionDefinition:
    return ActionDefinition(
        kind='telegram.request_confirmation',
        description='Send an auditable approve/reject operator confirmation request',
        expects=ContextSpec(
            required=[
                ContextFieldSpec(name='chat_id', type='integer', description='Target chat id'),
                ContextFieldSpec(name='text', type='string', description='Confirmation prompt'),
                ContextFieldSpec(name='correlation_id', type='string', description='Stable confirmation/correlation id'),
                ContextFieldSpec(name='source', type='string', description='Stable audit source token'),
            ],
            optional=[
                ContextFieldSpec(name='timeout_seconds', type='integer', description='Confirmation timeout metadata'),
                ContextFieldSpec(name='default_action', type='string', description='approve or reject timeout default metadata'),
                ContextFieldSpec(name='approve_label', type='string', description='Approve button label'),
                ContextFieldSpec(name='reject_label', type='string', description='Reject button label'),
                ContextFieldSpec(name='reply_to_message_id', type='integer', description='Optional reply target'),
            ],
        ),
    )


def _send_progress_definition() -> ActionDefinition:
    return ActionDefinition(
        kind='telegram.send_progress',
        description='Send a compact structured progress/phase tracker message',
        expects=ContextSpec(
            required=[
                ContextFieldSpec(name='chat_id', type='integer', description='Target chat id'),
                ContextFieldSpec(name='title', type='string', description='Progress title'),
                ContextFieldSpec(name='phases', type='array', description='Ordered unique phase labels'),
                ContextFieldSpec(name='current_phase', type='integer', description='Current 1-based phase, or 0 while pending'),
            ],
            optional=[
                ContextFieldSpec(name='status', type='string', description='pending|running|complete|failed'),
                ContextFieldSpec(name='detail', type='string', description='Optional compact status detail'),
                ContextFieldSpec(name='reply_to_message_id', type='integer', description='Optional reply target'),
            ],
        ),
    )


def _update_progress_definition() -> ActionDefinition:
    return ActionDefinition(
        kind='telegram.update_progress',
        description='Update an existing structured progress tracker in place',
        expects=ContextSpec(
            required=[
                ContextFieldSpec(name='chat_id', type='integer', description='Target chat id'),
                ContextFieldSpec(name='message_id', type='integer', description='Bot-authored progress message id'),
                ContextFieldSpec(name='title', type='string', description='Progress title'),
                ContextFieldSpec(name='phases', type='array', description='Ordered unique phase labels'),
                ContextFieldSpec(name='current_phase', type='integer', description='Current 1-based phase, or 0 while pending'),
            ],
            optional=[
                ContextFieldSpec(name='status', type='string', description='pending|running|complete|failed'),
                ContextFieldSpec(name='detail', type='string', description='Optional compact status detail'),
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
                ContextFieldSpec(name='reply_markup', type='json_object', description='InlineKeyboardMarkup object or JSON object string'),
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
    events = [
        _enrich_structured_callback(EventEnvelope.model_validate(item))
        for item in bridge.build_cb_events(update, source=source)
    ]
    update_id = update.get('update_id', '?')
    update_type = bridge.detect_update_type(update)
    if not events:
        _log.info(
            "Telegram update produced no Call Baxter events: update_id=%s update_type=%s source=%s payload_keys=%s",
            update_id,
            update_type,
            source,
            sorted(update),
        )
    else:
        _log.info(
            "Telegram update normalized: update_id=%s update_type=%s events=%d",
            update_id,
            update_type,
            len(events),
        )
    return events


def _enrich_structured_callback(event: EventEnvelope) -> EventEnvelope:
    if event.kind != 'telegram.callback_query.new':
        return event
    payload = event.attrs.get('data')
    if not isinstance(payload, str):
        return event
    try:
        parsed = parse_callback_data(payload)
    except ValueError:
        return event
    return event.model_copy(
        update={
            'attrs': {
                **event.attrs,
                'interaction_kind': parsed.kind,
                'correlation_id': parsed.correlation_id,
                'interaction_action': parsed.action,
                'interaction_source': parsed.source,
            }
        }
    )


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


def _latin1_bytes(value: Any, *, field: str) -> bytes:
    if isinstance(value, bytes):
        return value
    if not isinstance(value, str):
        raise ValueError(f'{field} must be bytes or a latin-1 string')
    try:
        return value.encode('latin-1')
    except UnicodeEncodeError as exc:
        raise ValueError(f'{field} must contain only latin-1 byte values') from exc


def _make_send_photo_executor(config: dict[str, Any]):
    def executor(action: ActionInvocation, _runtime: object) -> ActionResult:
        api = _build_api(config)
        try:
            result = api.send_photo(
                int(action.args['chat_id']),
                _latin1_bytes(action.args['data'], field='telegram.send_photo data'),
                str(action.args['filename']),
                caption=str(action.args['caption']) if action.args.get('caption') is not None else None,
            )
            return ActionResult(ok=True, code='telegram.send_photo', outputs={'payload': result})
        finally:
            _close_api(api)

    return executor


def _make_send_document_executor(config: dict[str, Any]):
    def executor(action: ActionInvocation, _runtime: object) -> ActionResult:
        api = _build_api(config)
        try:
            result = api.send_document(
                int(action.args['chat_id']),
                _latin1_bytes(action.args['data'], field='telegram.send_document data'),
                str(action.args['filename']),
                caption=str(action.args['caption']) if action.args.get('caption') is not None else None,
            )
            return ActionResult(ok=True, code='telegram.send_document', outputs={'payload': result})
        finally:
            _close_api(api)

    return executor


def _make_set_message_reaction_executor(config: dict[str, Any]):
    def executor(action: ActionInvocation, _runtime: object) -> ActionResult:
        api = _build_api(config)
        try:
            result = api.set_message_reaction(
                int(action.args['chat_id']),
                int(action.args['message_id']),
                str(action.args['emoji']),
                is_big=bool(action.args.get('is_big', False)),
            )
            return ActionResult(
                ok=True,
                code='telegram.set_message_reaction',
                outputs={'payload': result},
            )
        finally:
            _close_api(api)

    return executor


def _make_delete_message_executor(config: dict[str, Any]):
    def executor(action: ActionInvocation, _runtime: object) -> ActionResult:
        api = _build_api(config)
        try:
            result = api.delete_message(
                int(action.args['chat_id']),
                int(action.args['message_id']),
            )
            return ActionResult(ok=True, code='telegram.delete_message', outputs={'payload': result})
        finally:
            _close_api(api)

    return executor


def _make_pin_chat_message_executor(config: dict[str, Any]):
    def executor(action: ActionInvocation, _runtime: object) -> ActionResult:
        api = _build_api(config)
        try:
            result = api.pin_chat_message(
                int(action.args['chat_id']),
                int(action.args['message_id']),
                disable_notification=bool(action.args.get('disable_notification', False)),
            )
            return ActionResult(ok=True, code='telegram.pin_chat_message', outputs={'payload': result})
        finally:
            _close_api(api)

    return executor


def _make_unpin_chat_message_executor(config: dict[str, Any]):
    def executor(action: ActionInvocation, _runtime: object) -> ActionResult:
        api = _build_api(config)
        try:
            result = api.unpin_chat_message(
                int(action.args['chat_id']),
                int(action.args['message_id']),
            )
            return ActionResult(ok=True, code='telegram.unpin_chat_message', outputs={'payload': result})
        finally:
            _close_api(api)

    return executor


def _edit_message(
    api: Any,
    action: ActionInvocation,
    *,
    text: str,
    reply_markup: Any | None = None,
) -> tuple[Any | None, bool]:
    try:
        return (
            api.edit_message_text(
                int(action.args['chat_id']),
                int(action.args['message_id']),
                text,
                reply_markup=reply_markup,
            ),
            False,
        )
    except Exception as exc:
        # Repeated taps, retried updates, and repeated progress observations may
        # legitimately render the same state twice. Telegram reports that as an
        # API error even though the desired state is already present.
        if 'message is not modified' in str(exc).lower():
            return None, True
        raise


def _make_decision_request_executor(config: dict[str, Any]):
    def executor(action: ActionInvocation, _runtime: object) -> ActionResult:
        interaction = build_decision_request(
            text=str(action.args['text']),
            correlation_id=str(action.args['correlation_id']),
            source=str(action.args['source']),
            options=action.args['options'],
            timeout_seconds=action.args.get('timeout_seconds'),
            default_action=action.args.get('default_action'),
        )
        api = _build_api(config)
        try:
            result = api.send_message(
                int(action.args['chat_id']),
                interaction.text,
                reply_to_message_id=(
                    int(action.args['reply_to_message_id'])
                    if action.args.get('reply_to_message_id') is not None
                    else None
                ),
                reply_markup=interaction.reply_markup,
            )
            return ActionResult(
                ok=True,
                code='telegram.request_decision',
                outputs={'payload': result, 'interaction': interaction.metadata},
            )
        finally:
            _close_api(api)

    return executor


def _make_confirmation_request_executor(config: dict[str, Any]):
    def executor(action: ActionInvocation, _runtime: object) -> ActionResult:
        interaction = build_confirmation_request(
            text=str(action.args['text']),
            correlation_id=str(action.args['correlation_id']),
            source=str(action.args['source']),
            timeout_seconds=action.args.get('timeout_seconds'),
            default_action=action.args.get('default_action'),
            approve_label=str(action.args.get('approve_label', 'Approve')),
            reject_label=str(action.args.get('reject_label', 'Reject')),
        )
        api = _build_api(config)
        try:
            result = api.send_message(
                int(action.args['chat_id']),
                interaction.text,
                reply_to_message_id=(
                    int(action.args['reply_to_message_id'])
                    if action.args.get('reply_to_message_id') is not None
                    else None
                ),
                reply_markup=interaction.reply_markup,
            )
            return ActionResult(
                ok=True,
                code='telegram.request_confirmation',
                outputs={'payload': result, 'interaction': interaction.metadata},
            )
        finally:
            _close_api(api)

    return executor


def _render_progress_args(action: ActionInvocation) -> str:
    return render_progress_message(
        title=str(action.args['title']),
        phases=action.args['phases'],
        current_phase=int(action.args['current_phase']),
        status=cast(ProgressStatus, str(action.args.get('status', 'running'))),
        detail=str(action.args['detail']) if action.args.get('detail') is not None else None,
    )


def _make_send_progress_executor(config: dict[str, Any]):
    def executor(action: ActionInvocation, _runtime: object) -> ActionResult:
        text = _render_progress_args(action)
        api = _build_api(config)
        try:
            result = api.send_message(
                int(action.args['chat_id']),
                text,
                reply_to_message_id=(
                    int(action.args['reply_to_message_id'])
                    if action.args.get('reply_to_message_id') is not None
                    else None
                ),
            )
            return ActionResult(
                ok=True,
                code='telegram.send_progress',
                outputs={'payload': result, 'progress_text': text},
            )
        finally:
            _close_api(api)

    return executor


def _make_update_progress_executor(config: dict[str, Any]):
    def executor(action: ActionInvocation, _runtime: object) -> ActionResult:
        text = _render_progress_args(action)
        api = _build_api(config)
        try:
            result, unchanged = _edit_message(api, action, text=text)
            if unchanged:
                return ActionResult(
                    ok=True,
                    code='telegram.update_progress.unchanged',
                    outputs={'unchanged': True, 'progress_text': text},
                )
            return ActionResult(
                ok=True,
                code='telegram.update_progress',
                outputs={'payload': result, 'progress_text': text},
            )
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
            result, unchanged = _edit_message(
                api,
                action,
                text=str(action.args['text']),
                reply_markup=action.args.get('reply_markup'),
            )
            if unchanged:
                return ActionResult(
                    ok=True,
                    code='telegram.edit_message_text.unchanged',
                    outputs={'unchanged': True},
                )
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
    return telegram_bot_api(str(bot_token), str(config.get('api_base', _TELEGRAM_API_BASE)))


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
