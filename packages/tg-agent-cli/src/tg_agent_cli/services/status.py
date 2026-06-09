from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from ..api.client import TelegramBotApi
from ..domain.models import BotIdentity, BotStatus, WebhookStatus
from ..store.db import Database


def _parse_unix(value: int | None) -> datetime | None:
    if value is None:
        return None
    return datetime.fromtimestamp(value, tz=timezone.utc)


class StatusService:
    def __init__(self, db: Database, api: TelegramBotApi | None = None, bot_ref: str = 'bot:main'):
        self.db = db
        self.api = api
        self.bot_ref = bot_ref

    def get_status(self, live: bool = False) -> BotStatus:
        stats = {
            'updates': self.db.table_count('tg_updates'),
            'chats': self.db.table_count('tg_chats'),
            'users': self.db.table_count('tg_users'),
            'messages': self.db.table_count('tg_messages'),
            'callbacks': self.db.table_count('tg_callback_queries'),
            'actions': self.db.table_count('tg_actions'),
            'media': self.db.table_count('tg_message_media'),
            'poll_schedules': self.db.table_count('tg_poll_schedules'),
            'poll_runs': self.db.table_count('tg_poll_runs'),
        }
        mode: Literal['webhook', 'polling', 'idle'] = 'idle'
        me = None
        webhook = None
        if live and self.api is not None:
            me_payload = self.api.get_me()
            webhook_payload = self.api.get_webhook_info()
            me = BotIdentity(**me_payload)
            webhook = WebhookStatus(
                url=webhook_payload.get('url'),
                has_custom_certificate=bool(webhook_payload.get('has_custom_certificate', False)),
                pending_update_count=webhook_payload.get('pending_update_count', 0),
                last_error_date=_parse_unix(webhook_payload.get('last_error_date')),
                last_error_message=webhook_payload.get('last_error_message'),
                max_connections=webhook_payload.get('max_connections'),
                ip_address=webhook_payload.get('ip_address'),
                allowed_updates=webhook_payload.get('allowed_updates', []),
            )
            mode = 'webhook' if webhook.url else 'polling'
            bot_id = self.db.ensure_bot(self.bot_ref, token_hint='configured')
            self.db.record_webhook_snapshot(bot_id, webhook_payload)
        return BotStatus(bot_ref=self.bot_ref, mode=mode, db_stats=stats, me=me, webhook=webhook)

    def get_webhook_status(self) -> WebhookStatus:
        if self.api is None:
            raise RuntimeError('bot_token is required for live webhook status')
        webhook_payload = self.api.get_webhook_info()
        bot_id = self.db.ensure_bot(self.bot_ref, token_hint='configured')
        self.db.record_webhook_snapshot(bot_id, webhook_payload)
        return WebhookStatus(
            url=webhook_payload.get('url'),
            has_custom_certificate=bool(webhook_payload.get('has_custom_certificate', False)),
            pending_update_count=webhook_payload.get('pending_update_count', 0),
            last_error_date=_parse_unix(webhook_payload.get('last_error_date')),
            last_error_message=webhook_payload.get('last_error_message'),
            max_connections=webhook_payload.get('max_connections'),
            ip_address=webhook_payload.get('ip_address'),
            allowed_updates=webhook_payload.get('allowed_updates', []),
        )
