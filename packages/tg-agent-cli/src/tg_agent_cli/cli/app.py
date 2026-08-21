from __future__ import annotations

import json
from contextlib import redirect_stdout
from contextvars import ContextVar
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field
from pydantic_settings import (
    BaseSettings,
    CliApp,
    CliPositionalArg,
    CliSubCommand,
    SettingsConfigDict,
)

from ..api.client import TelegramBotApi
from ..config import APP_SETTINGS
from ..ingest.normalize import MediaPolicy, ingest_update
from ..renderers import render_auto
from ..services.actions import ActionQueryService, ActionService
from ..services.callbacks import CallbackQueryService
from ..services.media import MediaQueryService
from ..services.messages import MessageQueryService
from ..services.operator_tools import OperatorQueryService
from ..services.polling import HookRegistry, PollingService
from ..services.status import StatusService
from ..services.updates import UpdateQueryService
from ..store.db import Database

# Context variable to pass shared CLI context to subcommands
_cli_context: ContextVar[CliContext] = ContextVar("_cli_context")


def get_cli_context() -> CliContext:
    """Get the current CLI context instance."""
    return _cli_context.get()


class CliContext:
    """Shared context for CLI commands - holds database, API, and configuration."""

    def __init__(self, settings: "TgCliSettings"):
        self.settings = settings
        self.db = Database(settings.database_url)
        self.db.init_schema()
        self.api = (
            TelegramBotApi(settings.bot_token, settings.api_base)
            if settings.bot_token
            else None
        )
        self.media_policy = MediaPolicy(
            storage_mode=settings.media_storage_mode,
            base_dir=Path(settings.media_base_dir),
        )
        self.hooks = HookRegistry()


def _split_csv(value: str | None) -> list[str]:
    """Split a comma-separated value string into a list of stripped strings."""
    if value is None:
        return []
    return [item.strip() for item in value.split(",") if item.strip()]


def _require_api(ctx: CliContext) -> TelegramBotApi:
    """Require a valid API client, raising an error if bot_token is not set."""
    if ctx.api is None:
        raise RuntimeError("bot_token is required for live Telegram API commands")
    return ctx.api


# ============================================================================
# Status Commands
# ============================================================================


class StatusCommand(BaseModel):
    """Show current status - bot info, webhook state, and database summary."""

    live: bool = Field(default=True, description="Fetch live status from Telegram API (default: on when bot_token is set)")

    def cli_cmd(self) -> None:
        ctx = get_cli_context()
        result = StatusService(ctx.db, ctx.api).get_status(live=self.live)
        print(render_auto(result, ctx.settings.output_format))


# ============================================================================
# Webhook Commands
# ============================================================================


class WebhookShowCommand(BaseModel):
    """Show current webhook configuration and status."""

    def cli_cmd(self) -> None:
        ctx = get_cli_context()
        result = StatusService(ctx.db, _require_api(ctx)).get_webhook_status()
        print(render_auto(result, ctx.settings.output_format))


class WebhookSetCommand(BaseModel):
    """Set webhook URL for receiving updates."""

    url: str = Field(description="The webhook URL to set")
    allowed_updates: str | None = Field(
        default=None, description="Comma-separated list of update types to receive"
    )

    def cli_cmd(self) -> None:
        ctx = get_cli_context()
        api = _require_api(ctx)
        payload = api.set_webhook(self.url, _split_csv(self.allowed_updates))
        print(render_auto(payload, ctx.settings.output_format))


class WebhookDeleteCommand(BaseModel):
    """Delete webhook and return to getUpdates polling mode."""

    drop_pending_updates: bool = Field(
        default=False, description="Drop all pending updates when deleting webhook"
    )

    def cli_cmd(self) -> None:
        ctx = get_cli_context()
        payload = _require_api(ctx).delete_webhook(
            drop_pending_updates=self.drop_pending_updates
        )
        print(render_auto(payload, ctx.settings.output_format))


class WebhookGroup(BaseModel):
    """Manage Telegram webhooks for receiving updates."""

    show: CliSubCommand[WebhookShowCommand] = Field(
        description="Show current webhook configuration"
    )
    set: CliSubCommand[WebhookSetCommand] = Field(description="Set webhook URL")
    delete: CliSubCommand[WebhookDeleteCommand] = Field(description="Delete webhook")

    def cli_cmd(self) -> None:
        CliApp.run_subcommand(self)


# ============================================================================
# Chat Commands
# ============================================================================


class ChatsListCommand(BaseModel):
    """List all chats with optional filtering."""

    search: str | None = Field(default=None, description="Search term to filter chats")
    limit: int = Field(default=100, description="Maximum number of chats to return")
    type: Literal["private", "group", "supergroup", "channel"] | None = Field(
        default=None, description="Filter by chat type"
    )

    def cli_cmd(self) -> None:
        ctx = get_cli_context()
        result = MessageQueryService(ctx.db).list_chats(
            search=self.search, type_filter=self.type, limit=self.limit
        )
        print(render_auto(result, ctx.settings.output_format))


class ChatsShowCommand(BaseModel):
    """Show details of a specific chat."""

    chat_ref: CliPositionalArg[str] = Field(description="Reference ID of the chat")

    def cli_cmd(self) -> None:
        ctx = get_cli_context()
        result = MessageQueryService(ctx.db).get_chat(self.chat_ref)
        print(render_auto(result, ctx.settings.output_format))


class ChatsGroup(BaseModel):
    """Browse and query Telegram chats."""

    list: CliSubCommand[ChatsListCommand] = Field(
        description="List all chats with optional filtering"
    )
    show: CliSubCommand[ChatsShowCommand] = Field(
        description="Show details of a specific chat"
    )

    def cli_cmd(self) -> None:
        CliApp.run_subcommand(self)


# ============================================================================
# Chat Operator Commands
# ============================================================================


class ChatStatsCommand(BaseModel):
    """Show message, callback, activity, and response-time stats for one chat."""

    chat_ref: CliPositionalArg[str] = Field(description="Reference ID of the chat")

    def cli_cmd(self) -> None:
        ctx = get_cli_context()
        result = OperatorQueryService(ctx.db).chat_stats(self.chat_ref)
        print(render_auto(result, ctx.settings.output_format))


class ChatGroup(BaseModel):
    """Inspect operator-oriented analytics for one Telegram chat."""

    stats: CliSubCommand[ChatStatsCommand] = Field(
        description="Show message counts, response times, and active hours"
    )

    def cli_cmd(self) -> None:
        CliApp.run_subcommand(self)


# ============================================================================
# Message Commands
# ============================================================================


class MessagesListCommand(BaseModel):
    """List messages with optional filtering."""

    chat_ref: str | None = Field(default=None, description="Filter by chat reference")
    search: str | None = Field(default=None, description="Search term in message text")
    media_kind: str | None = Field(default=None, description="Filter by media type")
    limit: int = Field(default=100, description="Maximum number of messages to return")

    def cli_cmd(self) -> None:
        ctx = get_cli_context()
        result = MessageQueryService(ctx.db).list_messages(
            chat_ref=self.chat_ref,
            search=self.search,
            media_kind=self.media_kind,
            limit=self.limit,
        )
        print(render_auto(result, ctx.settings.output_format))


class MessagesGroup(BaseModel):
    """Query stored messages."""

    list: CliSubCommand[MessagesListCommand] = Field(
        description="List messages with optional filtering"
    )

    def cli_cmd(self) -> None:
        CliApp.run_subcommand(self)


class MessageShowCommand(BaseModel):
    """Show details of a specific message including entities, media, and callbacks."""

    message_ref: CliPositionalArg[str] = Field(
        description="Reference ID of the message"
    )

    def cli_cmd(self) -> None:
        ctx = get_cli_context()
        payload = {
            "message": MessageQueryService(ctx.db).get_message(self.message_ref),
            "entities": MessageQueryService(ctx.db).list_entities(self.message_ref),
            "media": MediaQueryService(ctx.db).list_media(message_ref=self.message_ref),
            "callbacks": CallbackQueryService(ctx.db).list_callbacks(
                message_ref=self.message_ref
            ),
        }
        print(render_auto(payload, ctx.settings.output_format))


class MessageGroup(BaseModel):
    """Inspect individual messages."""

    show: CliSubCommand[MessageShowCommand] = Field(
        description="Show details of a specific message"
    )

    def cli_cmd(self) -> None:
        CliApp.run_subcommand(self)


# ============================================================================
# Update Commands
# ============================================================================


class UpdatesListCommand(BaseModel):
    """List processed updates with optional filtering."""

    kind: str | None = Field(default=None, description="Filter by update kind")
    source: str | None = Field(default=None, description="Filter by source")
    status: str | None = Field(default=None, description="Filter by processing status")
    limit: int = Field(default=100, description="Maximum number of updates to return")

    def cli_cmd(self) -> None:
        ctx = get_cli_context()
        result = UpdateQueryService(ctx.db).list_updates(
            kind=self.kind, source=self.source, status=self.status, limit=self.limit
        )
        print(render_auto(result, ctx.settings.output_format))


class UpdateShowCommand(BaseModel):
    """Show details of a specific update."""

    update_ref: CliPositionalArg[str] = Field(description="Reference ID of the update")

    def cli_cmd(self) -> None:
        ctx = get_cli_context()
        result = UpdateQueryService(ctx.db).get_update(self.update_ref)
        print(render_auto(result, ctx.settings.output_format))


class UpdatesGroup(BaseModel):
    """Query processed Telegram updates."""

    list: CliSubCommand[UpdatesListCommand] = Field(
        description="List processed updates with optional filtering"
    )
    show: CliSubCommand[UpdateShowCommand] = Field(
        description="Show details of a specific update"
    )

    def cli_cmd(self) -> None:
        CliApp.run_subcommand(self)


# ============================================================================
# Callback Query Commands
# ============================================================================


class CallbacksListCommand(BaseModel):
    """List callback queries with optional filtering."""

    message_ref: str | None = Field(
        default=None, description="Filter by message reference"
    )
    answered: bool | None = Field(default=None, description="Filter by answered status")
    limit: int = Field(default=100, description="Maximum number of callbacks to return")

    def cli_cmd(self) -> None:
        ctx = get_cli_context()
        result = CallbackQueryService(ctx.db).list_callbacks(
            message_ref=self.message_ref, answered=self.answered, limit=self.limit
        )
        print(render_auto(result, ctx.settings.output_format))


class CallbacksShowCommand(BaseModel):
    """Show details of a specific callback query."""

    callback_ref: CliPositionalArg[str] = Field(
        description="Reference ID of the callback"
    )

    def cli_cmd(self) -> None:
        ctx = get_cli_context()
        result = CallbackQueryService(ctx.db).get_callback(self.callback_ref)
        print(render_auto(result, ctx.settings.output_format))


class CallbacksGroup(BaseModel):
    """Query callback queries from inline keyboards."""

    list: CliSubCommand[CallbacksListCommand] = Field(
        description="List callback queries with optional filtering"
    )
    show: CliSubCommand[CallbacksShowCommand] = Field(
        description="Show details of a specific callback query"
    )

    def cli_cmd(self) -> None:
        CliApp.run_subcommand(self)


# ============================================================================
# Callback Operator Commands
# ============================================================================


class CallbackAuditCommand(BaseModel):
    """Trace a callback query to its actor, source message, and ack actions."""

    callback_ref: CliPositionalArg[str] = Field(
        description="Reference ID of the callback"
    )

    def cli_cmd(self) -> None:
        ctx = get_cli_context()
        result = OperatorQueryService(ctx.db).callback_audit(self.callback_ref)
        print(render_auto(result, ctx.settings.output_format))


class CallbackGroup(BaseModel):
    """Inspect one callback query as an operator audit trail."""

    audit: CliSubCommand[CallbackAuditCommand] = Field(
        description="Trace a callback to its source message and actions"
    )

    def cli_cmd(self) -> None:
        CliApp.run_subcommand(self)


# ============================================================================
# Media Commands
# ============================================================================


class MediaListCommand(BaseModel):
    """List media files with optional filtering."""

    message_ref: str | None = Field(
        default=None, description="Filter by message reference"
    )
    chat_ref: str | None = Field(default=None, description="Filter by chat reference")
    media_kind: str | None = Field(default=None, description="Filter by media type")
    download_status: str | None = Field(
        default=None, description="Filter by download status"
    )
    limit: int = Field(
        default=100, description="Maximum number of media items to return"
    )

    def cli_cmd(self) -> None:
        ctx = get_cli_context()
        result = MediaQueryService(ctx.db).list_media(
            message_ref=self.message_ref,
            chat_ref=self.chat_ref,
            media_kind=self.media_kind,
            download_status=self.download_status,
            limit=self.limit,
        )
        print(render_auto(result, ctx.settings.output_format))


class MediaShowCommand(BaseModel):
    """Show details of a specific media file."""

    media_ref: CliPositionalArg[str] = Field(description="Reference ID of the media")

    def cli_cmd(self) -> None:
        ctx = get_cli_context()
        result = MediaQueryService(ctx.db).get_media(self.media_ref)
        print(render_auto(result, ctx.settings.output_format))


class MediaGroup(BaseModel):
    """Query and inspect media files."""

    list: CliSubCommand[MediaListCommand] = Field(
        description="List media files with optional filtering"
    )
    show: CliSubCommand[MediaShowCommand] = Field(
        description="Show details of a specific media file"
    )

    def cli_cmd(self) -> None:
        CliApp.run_subcommand(self)


# ============================================================================
# Action Commands
# ============================================================================


class ActionsListCommand(BaseModel):
    """List actions that have been sent/executed."""

    subject_ref: str | None = Field(
        default=None, description="Filter by subject reference"
    )
    action_kind: str | None = Field(default=None, description="Filter by action kind")
    limit: int = Field(default=100, description="Maximum number of actions to return")

    def cli_cmd(self) -> None:
        ctx = get_cli_context()
        result = ActionQueryService(ctx.db).list_actions(
            subject_ref=self.subject_ref,
            action_kind=self.action_kind,
            limit=self.limit,
        )
        print(render_auto(result, ctx.settings.output_format))


class ActionsShowCommand(BaseModel):
    """Show details of a specific action."""

    action_ref: CliPositionalArg[str] = Field(description="Reference ID of the action")

    def cli_cmd(self) -> None:
        ctx = get_cli_context()
        result = ActionQueryService(ctx.db).get_action(self.action_ref)
        print(render_auto(result, ctx.settings.output_format))


class ActionsGroup(BaseModel):
    """Query sent actions and their results."""

    list: CliSubCommand[ActionsListCommand] = Field(
        description="List actions that have been sent"
    )
    show: CliSubCommand[ActionsShowCommand] = Field(
        description="Show details of a specific action"
    )

    def cli_cmd(self) -> None:
        CliApp.run_subcommand(self)


# ============================================================================
# Ingest Commands
# ============================================================================


class IngestUpdateCommand(BaseModel):
    """Ingest a raw Telegram update from a JSON file."""

    file: str = Field(description="Path to JSON file containing the update")
    bot_ref: str = Field(default="bot:main", description="Bot reference for the update")
    source: str = Field(
        default="inject", description="Source identifier for the update"
    )

    def cli_cmd(self) -> None:
        ctx = get_cli_context()
        payload = json.loads(Path(self.file).read_text(encoding="utf-8"))
        result = ingest_update(
            ctx.db,
            bot_ref=self.bot_ref,
            source=self.source,
            update=payload,
            api=ctx.api,
            media_policy=ctx.media_policy,
        )
        print(result)


class IngestGroup(BaseModel):
    """Ingest raw Telegram updates for testing and debugging."""

    update: CliSubCommand[IngestUpdateCommand] = Field(
        description="Ingest a raw Telegram update from a JSON file"
    )

    def cli_cmd(self) -> None:
        CliApp.run_subcommand(self)


# ============================================================================
# Send Commands
# ============================================================================


class SendTextCommand(BaseModel):
    """Send a text message to a chat."""

    chat_ref: str = Field(description="Reference ID of the target chat")
    text: str = Field(description="Text message to send")

    def cli_cmd(self) -> None:
        ctx = get_cli_context()
        result = ActionService(ctx.db, _require_api(ctx)).send_text(
            self.chat_ref, self.text
        )
        print(render_auto(result, ctx.settings.output_format))


class SendPhotoCommand(BaseModel):
    """Send a photo to a chat."""

    chat_ref: str = Field(description="Reference ID of the target chat")
    file: str = Field(description="Path to photo file or file ID")
    caption: str | None = Field(default=None, description="Photo caption")

    def cli_cmd(self) -> None:
        ctx = get_cli_context()
        result = ActionService(ctx.db, _require_api(ctx)).send_photo(
            self.chat_ref, self.file, self.caption
        )
        print(render_auto(result, ctx.settings.output_format))


class SendDocumentCommand(BaseModel):
    """Send a document to a chat."""

    chat_ref: str = Field(description="Reference ID of the target chat")
    file: str = Field(description="Path to document file or file ID")
    caption: str | None = Field(default=None, description="Document caption")

    def cli_cmd(self) -> None:
        ctx = get_cli_context()
        result = ActionService(ctx.db, _require_api(ctx)).send_document(
            self.chat_ref, self.file, self.caption
        )
        print(render_auto(result, ctx.settings.output_format))


class SendGroup(BaseModel):
    """Send messages to chats."""

    text: CliSubCommand[SendTextCommand] = Field(description="Send a text message")
    photo: CliSubCommand[SendPhotoCommand] = Field(description="Send a photo")
    document: CliSubCommand[SendDocumentCommand] = Field(description="Send a document")

    def cli_cmd(self) -> None:
        CliApp.run_subcommand(self)


# ============================================================================
# Reply/React Commands
# ============================================================================


class ReplyCommand(BaseModel):
    """Reply to a message."""

    message_ref: CliPositionalArg[str] = Field(
        description="Reference ID of the message to reply to"
    )
    text: str = Field(description="Reply text")

    def cli_cmd(self) -> None:
        ctx = get_cli_context()
        result = ActionService(ctx.db, _require_api(ctx)).reply(
            self.message_ref, self.text
        )
        print(render_auto(result, ctx.settings.output_format))


class ReactCommand(BaseModel):
    """React to a message with an emoji."""

    message_ref: CliPositionalArg[str] = Field(
        description="Reference ID of the message"
    )
    emoji: str = Field(description="Emoji to react with")
    big: bool = Field(default=False, description="Use big emoji reaction")

    def cli_cmd(self) -> None:
        ctx = get_cli_context()
        result = ActionService(ctx.db, _require_api(ctx)).react(
            self.message_ref, self.emoji, self.big
        )
        print(render_auto(result, ctx.settings.output_format))


class AckCommand(BaseModel):
    """Answer a callback query."""

    callback_ref: CliPositionalArg[str] = Field(
        description="Reference ID of the callback"
    )
    text: str | None = Field(default=None, description="Notification text")
    alert: bool = Field(default=False, description="Show as an alert instead of toast")

    def cli_cmd(self) -> None:
        ctx = get_cli_context()
        result = ActionService(ctx.db, _require_api(ctx)).ack(
            self.callback_ref, self.text, self.alert
        )
        print(render_auto(result, ctx.settings.output_format))


# ============================================================================
# Conversation Export
# ============================================================================


class ExportCommand(BaseModel):
    """Export a chat or forum thread as chronological Markdown."""

    chat_ref: CliPositionalArg[str] = Field(description="Reference ID of the chat")
    thread_id: int | None = Field(default=None, description="Optional forum thread ID")
    limit: int = Field(default=1000, description="Maximum messages to export")
    output: str | None = Field(default=None, description="Optional Markdown output path")

    def cli_cmd(self) -> None:
        ctx = get_cli_context()
        markdown = OperatorQueryService(ctx.db).export_markdown(
            self.chat_ref,
            thread_id=self.thread_id,
            limit=self.limit,
        )
        if self.output is None:
            print(markdown, end="")
            return
        path = Path(self.output)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(markdown, encoding="utf-8")
        print(path)


# ============================================================================
# Message Management Commands
# ============================================================================


class DeleteCommand(BaseModel):
    """Delete a message."""

    message_ref: CliPositionalArg[str] = Field(
        description="Reference ID of the message to delete"
    )

    def cli_cmd(self) -> None:
        ctx = get_cli_context()
        result = ActionService(ctx.db, _require_api(ctx)).delete(self.message_ref)
        print(render_auto(result, ctx.settings.output_format))


class PinCommand(BaseModel):
    """Pin a message in a chat."""

    message_ref: CliPositionalArg[str] = Field(
        description="Reference ID of the message to pin"
    )
    disable_notification: bool = Field(
        default=False, description="Send without notification"
    )

    def cli_cmd(self) -> None:
        ctx = get_cli_context()
        result = ActionService(ctx.db, _require_api(ctx)).pin(
            self.message_ref, self.disable_notification
        )
        print(render_auto(result, ctx.settings.output_format))


class UnpinCommand(BaseModel):
    """Unpin a message in a chat."""

    message_ref: CliPositionalArg[str] = Field(
        description="Reference ID of the message to unpin"
    )

    def cli_cmd(self) -> None:
        ctx = get_cli_context()
        result = ActionService(ctx.db, _require_api(ctx)).unpin(self.message_ref)
        print(render_auto(result, ctx.settings.output_format))


# ============================================================================
# Poll Commands
# ============================================================================


class PollOnceCommand(BaseModel):
    """Poll for updates once (one-shot polling)."""

    timeout_seconds: int | None = Field(
        default=None, description="Timeout in seconds (uses default if not specified)"
    )
    limit: int | None = Field(
        default=None,
        description="Maximum updates to fetch (uses default if not specified)",
    )
    allowed_updates: str | None = Field(
        default=None, description="Comma-separated list of update types"
    )
    source: str = Field(
        default="poll-manual", description="Source identifier for polling"
    )
    hook_names: str | None = Field(
        default=None, description="Comma-separated list of hooks to run"
    )

    def cli_cmd(self) -> None:
        ctx = get_cli_context()
        service = PollingService(
            ctx.db,
            _require_api(ctx),
            hook_registry=ctx.hooks,
            media_policy=ctx.media_policy,
        )
        result = service.run_once(
            timeout_seconds=self.timeout_seconds or ctx.settings.poll_timeout_seconds,
            limit=self.limit or ctx.settings.poll_limit,
            allowed_updates=_split_csv(self.allowed_updates)
            or _split_csv(ctx.settings.poll_allowed_updates),
            source=self.source,
            hook_names=_split_csv(self.hook_names),
        )
        print(render_auto(result, ctx.settings.output_format))


class PollSchedulesListCommand(BaseModel):
    """List all polling schedules."""

    def cli_cmd(self) -> None:
        ctx = get_cli_context()
        service = PollingService(
            ctx.db,
            ctx.api or TelegramBotApi("offline", ctx.settings.api_base),
            hook_registry=ctx.hooks,
            media_policy=ctx.media_policy,
        )
        result = service.list_schedules()
        print(render_auto(result, ctx.settings.output_format))


class PollSchedulesAddCommand(BaseModel):
    """Add a new polling schedule."""

    name: str = Field(description="Unique name for the schedule")
    interval_seconds: int = Field(description="Polling interval in seconds")
    timeout_seconds: int | None = Field(default=None, description="Timeout per poll")
    limit: int | None = Field(default=None, description="Maximum updates per poll")
    allowed_updates: str | None = Field(
        default=None, description="Comma-separated update types"
    )
    hook_names: str | None = Field(
        default=None, description="Comma-separated hooks to run"
    )
    source: str = Field(default="poll-schedule", description="Source identifier")
    disabled: bool = Field(
        default=False, description="Create schedule in disabled state"
    )

    def cli_cmd(self) -> None:
        ctx = get_cli_context()
        service = PollingService(
            ctx.db,
            ctx.api or TelegramBotApi("offline", ctx.settings.api_base),
            hook_registry=ctx.hooks,
            media_policy=ctx.media_policy,
        )
        result = service.create_schedule(
            name=self.name,
            interval_seconds=self.interval_seconds,
            timeout_seconds=self.timeout_seconds or ctx.settings.poll_timeout_seconds,
            limit=self.limit or ctx.settings.poll_limit,
            allowed_updates=_split_csv(self.allowed_updates)
            or _split_csv(ctx.settings.poll_allowed_updates),
            hook_names=_split_csv(self.hook_names),
            source=self.source,
            enabled=not self.disabled,
        )
        print(render_auto(result, ctx.settings.output_format))


class PollSchedulesRunDueCommand(BaseModel):
    """Run all due polling schedules manually."""

    def cli_cmd(self) -> None:
        ctx = get_cli_context()
        service = PollingService(
            ctx.db,
            _require_api(ctx),
            hook_registry=ctx.hooks,
            media_policy=ctx.media_policy,
        )
        result = service.run_due_schedules()
        print(render_auto(result, ctx.settings.output_format))


class PollSchedulesGroup(BaseModel):
    """Manage polling schedules."""

    list: CliSubCommand[PollSchedulesListCommand] = Field(
        description="List all polling schedules"
    )
    add: CliSubCommand[PollSchedulesAddCommand] = Field(
        description="Add a new polling schedule"
    )
    run_due: CliSubCommand[PollSchedulesRunDueCommand] = Field(
        description="Run all due polling schedules manually"
    )

    def cli_cmd(self) -> None:
        CliApp.run_subcommand(self)


class PollRunsListCommand(BaseModel):
    """List polling run history."""

    schedule_name: str | None = Field(
        default=None, description="Filter by schedule name"
    )
    limit: int = Field(default=50, description="Maximum runs to return")

    def cli_cmd(self) -> None:
        ctx = get_cli_context()
        service = PollingService(
            ctx.db,
            _require_api(ctx),
            hook_registry=ctx.hooks,
            media_policy=ctx.media_policy,
        )
        result = service.list_runs(schedule_name=self.schedule_name, limit=self.limit)
        print(render_auto(result, ctx.settings.output_format))


class PollRunsGroup(BaseModel):
    """Query polling run history."""

    list: CliSubCommand[PollRunsListCommand] = Field(
        description="List polling run history"
    )

    def cli_cmd(self) -> None:
        CliApp.run_subcommand(self)


class PollGroup(BaseModel):
    """Poll for updates and manage polling schedules."""

    once: CliSubCommand[PollOnceCommand] = Field(description="Poll for updates once")
    schedules: CliSubCommand[PollSchedulesGroup] = Field(
        description="Manage polling schedules"
    )
    runs: CliSubCommand[PollRunsGroup] = Field(description="Query polling run history")

    def cli_cmd(self) -> None:
        CliApp.run_subcommand(self)


# ============================================================================
# Main Settings
# ============================================================================


class TgCliSettings(BaseSettings):
    """Browse-first Telegram operator CLI.

    Provides commands for querying messages, chats, updates, and managing
    Telegram bot interactions including webhooks and polling.
    """

    model_config = SettingsConfigDict(
        env_prefix="TGCLI_",
        # env_file="~/.config/tg-agent-cli/.env",
        env_nested_delimiter="__",
        extra="ignore",
        cli_use_class_docs_for_groups=True,
        cli_prog_name="tg",
        cli_kebab_case=True,
        cli_implicit_flags=True,
        cli_enforce_required=True,
    )

    database_url: str = Field(default_factory=lambda: APP_SETTINGS.database_url)
    bot_token: str | None = Field(
        default_factory=lambda: APP_SETTINGS.bot_token, description="Telegram bot token"
    )
    api_base: str = Field(
        default="https://api.telegram.org", description="Telegram API base URL"
    )
    output_format: Literal["short", "json", "yaml", "table"] = Field(
        default="short", description="Output format"
    )
    media_storage_mode: Literal["skip", "file", "blob"] = Field(
        default_factory=lambda: APP_SETTINGS.media.storage_mode,
        description="Media storage mode",
    )
    media_base_dir: str = Field(
        default_factory=lambda: APP_SETTINGS.media.base_dir,
        description="Base directory for media files",
    )
    poll_timeout_seconds: int = Field(
        default_factory=lambda: APP_SETTINGS.poll.timeout_seconds,
        description="Default polling timeout",
    )
    poll_limit: int = Field(
        default_factory=lambda: APP_SETTINGS.poll.limit,
        description="Default polling limit",
    )
    poll_allowed_updates: str = Field(
        default_factory=lambda: ",".join(APP_SETTINGS.poll.allowed_updates),
        description="Comma-separated allowed update types for polling",
    )

    # Subcommands
    status: CliSubCommand[StatusCommand]
    webhook: CliSubCommand[WebhookGroup]
    chats: CliSubCommand[ChatsGroup]
    chat: CliSubCommand[ChatGroup]
    messages: CliSubCommand[MessagesGroup]
    message: CliSubCommand[MessageGroup]
    updates: CliSubCommand[UpdatesGroup]
    callbacks: CliSubCommand[CallbacksGroup]
    callback: CliSubCommand[CallbackGroup]
    media: CliSubCommand[MediaGroup]
    actions: CliSubCommand[ActionsGroup]
    ingest: CliSubCommand[IngestGroup]
    send: CliSubCommand[SendGroup]
    reply: CliSubCommand[ReplyCommand]
    react: CliSubCommand[ReactCommand]
    ack: CliSubCommand[AckCommand]
    export: CliSubCommand[ExportCommand]
    delete: CliSubCommand[DeleteCommand]
    pin: CliSubCommand[PinCommand]
    unpin: CliSubCommand[UnpinCommand]
    poll: CliSubCommand[PollGroup]

    def cli_cmd(self) -> None:
        token = _cli_context.set(CliContext(self))
        try:
            CliApp.run_subcommand(self)
        finally:
            _cli_context.reset(token)


def main(argv: list[str] | None = None) -> int:
    """Main entry point for the CLI."""
    CliApp.run(TgCliSettings, cli_args=argv)
    return 0


def run_cli(argv: list[str] | None = None) -> str:
    """Helper for testing - runs CLI and returns output as string."""
    import io

    output = io.StringIO()
    with redirect_stdout(output):
        CliApp.run(TgCliSettings, cli_args=argv)
    return output.getvalue()
