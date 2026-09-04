from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field


class BotIdentity(BaseModel):
    id: int
    username: str | None = None
    first_name: str | None = None
    is_bot: bool = True


class WebhookStatus(BaseModel):
    url: str | None = None
    has_custom_certificate: bool = False
    pending_update_count: int = 0
    last_error_date: datetime | None = None
    last_error_message: str | None = None
    max_connections: int | None = None
    ip_address: str | None = None
    allowed_updates: list[str] = Field(default_factory=list)


class UpdateTypeCount(BaseModel):
    update_type: str
    count: int


class ChatActivity(BaseModel):
    chat_id: int
    type: str
    title: str | None = None
    username: str | None = None
    update_count: int = 0
    last_seen_at: datetime | None = None


class LatestUpdate(BaseModel):
    update_id: int
    update_type: str
    chat_id: int | None = None
    chat_title: str | None = None
    received_at: datetime | None = None


class PollingSummary(BaseModel):
    total_runs: int = 0
    successful_runs: int = 0
    failed_runs: int = 0
    last_run_at: datetime | None = None
    updates_ingested: int = 0


class BotStatus(BaseModel):
    bot_ref: str
    mode: Literal['webhook', 'polling', 'idle'] = 'idle'
    db_stats: dict[str, int] = Field(default_factory=dict)
    db_path: str | None = None
    updates_by_type: list[UpdateTypeCount] = Field(default_factory=list)
    active_chats: list[ChatActivity] = Field(default_factory=list)
    latest_update: LatestUpdate | None = None
    polling: PollingSummary | None = None
    me: BotIdentity | None = None
    webhook: WebhookStatus | None = None


class ChatSummary(BaseModel):
    ref: str
    chat_id: int
    type: Literal['private', 'group', 'supergroup', 'channel']
    title: str | None = None
    username: str | None = None
    first_name: str | None = None
    last_seen_at: datetime | None = None


class ChatDetail(ChatSummary):
    raw_chat: dict[str, Any] | None = None


class MessageSummary(BaseModel):
    ref: str
    chat_ref: str
    message_id: int
    date: datetime | None = None
    from_user_ref: str | None = None
    text_preview: str | None = None
    media_kind: str | None = None
    is_outbound: bool = False
    reply_to_ref: str | None = None
    thread_id: int | None = None


class MessageDetail(MessageSummary):
    text: str | None = None
    caption: str | None = None
    raw_message: dict[str, Any] = Field(default_factory=dict)


class MessageEntity(BaseModel):
    part: str
    entity_type: str
    offset: int
    length: int
    url: str | None = None
    language: str | None = None
    custom_emoji_id: str | None = None
    user_ref: str | None = None
    raw_entity: dict[str, Any] = Field(default_factory=dict)


class UpdateSummary(BaseModel):
    ref: str
    update_id: int | None = None
    update_type: str
    status: str
    chat_id: int | None = None
    message_id: int | None = None
    received_at: datetime | None = None


class UpdateDetail(UpdateSummary):
    raw_update: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None


class CallbackQuerySummary(BaseModel):
    ref: str
    message_ref: str | None = None
    from_user_ref: str | None = None
    data: str | None = None
    answered: bool = False
    received_at: datetime | None = None


class CallbackQueryDetail(CallbackQuerySummary):
    callback_query_id: str
    chat_instance: str | None = None
    inline_message_id: str | None = None
    game_short_name: str | None = None
    answered_at: datetime | None = None
    raw_callback: dict[str, Any] = Field(default_factory=dict)


class MediaAssetSummary(BaseModel):
    ref: str
    message_ref: str
    media_kind: str
    telegram_file_id: str | None = None
    telegram_file_unique_id: str | None = None
    file_name: str | None = None
    mime_type: str | None = None
    size_bytes: int | None = None
    storage_mode: Literal['skip', 'file', 'blob']
    download_status: Literal['pending', 'downloaded', 'failed', 'skipped']
    local_path: str | None = None
    created_at: datetime | None = None


class MediaAssetDetail(MediaAssetSummary):
    width: int | None = None
    height: int | None = None
    duration_seconds: int | None = None
    download_error: str | None = None
    raw_media: dict[str, Any] = Field(default_factory=dict)
    content_size: int | None = None


class ActionSummary(BaseModel):
    ref: str
    action_kind: str
    ok: bool | None = None
    subject_ref: str | None = None
    created_at: datetime | None = None
    finished_at: datetime | None = None
    error: str | None = None


class ActionDetail(ActionSummary):
    request: dict[str, Any] = Field(default_factory=dict)
    response: dict[str, Any] | None = None


class ActionResult(BaseModel):
    ref: str
    action_kind: str
    ok: bool | None = None
    subject_ref: str | None = None
    response: dict[str, Any] | None = None
    error: str | None = None


class PollScheduleRecord(BaseModel):
    name: str = Field(min_length=1)
    enabled: bool = True
    interval_seconds: int = Field(gt=0)
    timeout_seconds: int = Field(default=20, ge=0)
    limit: int = Field(default=100, ge=1, le=100)
    allowed_updates: list[str] = Field(default_factory=list)
    hook_names: list[str] = Field(default_factory=list)
    source: str = 'poll'
    last_offset: int | None = None
    last_run_at: datetime | None = None
    next_run_at: datetime | None = None


class PollRunRecord(BaseModel):
    ref: str
    schedule_name: str | None = None
    ok: bool
    update_refs: list[str] = Field(default_factory=list)
    processed_count: int = 0
    max_update_id: int | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    error: str | None = None


class PollHookEvent(BaseModel):
    schedule_name: str
    run_ref: str
    update_refs: list[str]
    updates: list[dict[str, Any]]


class MediaStorageSummary(BaseModel):
    storage_mode: Literal['skip', 'file', 'blob']
    base_dir: Path | None = None
