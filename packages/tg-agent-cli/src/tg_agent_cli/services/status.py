from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from ..api.client import TelegramBotApi
from ..domain.models import (
    BotIdentity,
    BotStatus,
    ChatActivity,
    LatestUpdate,
    PollingSummary,
    UpdateTypeCount,
    WebhookStatus,
)
from ..store.db import Database
from .parsing import parse_dt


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

        updates_by_type = self._updates_by_type()
        active_chats = self._active_chats()
        latest_update = self._latest_update()
        polling = self._polling_summary()

        return BotStatus(
            bot_ref=self.bot_ref,
            mode=mode,
            db_stats=stats,
            db_path=str(self.db.path),
            updates_by_type=updates_by_type,
            active_chats=active_chats,
            latest_update=latest_update,
            polling=polling,
            me=me,
            webhook=webhook,
        )

    def _updates_by_type(self) -> list[UpdateTypeCount]:
        rows = self.db.query_all(
            'SELECT update_type, COUNT(*) AS cnt FROM tg_updates GROUP BY update_type ORDER BY cnt DESC'
        )
        return [UpdateTypeCount(update_type=str(row['update_type']), count=int(row['cnt'])) for row in rows]

    def _active_chats(self, limit: int = 10) -> list[ChatActivity]:
        rows = self.db.query_all(
            '''
            SELECT c.chat_id, c.type, c.title, c.username, c.last_seen_at,
                   COUNT(u.id) AS update_count
            FROM tg_chats c
            LEFT JOIN tg_updates u ON u.chat_id = c.chat_id
            GROUP BY c.chat_id
            ORDER BY c.last_seen_at DESC
            LIMIT ?
            ''',
            (limit,),
        )
        return [
            ChatActivity(
                chat_id=int(row['chat_id']),
                type=str(row['type']),
                title=row['title'],
                username=row['username'],
                update_count=int(row['update_count']),
                last_seen_at=parse_dt(row['last_seen_at']),
            )
            for row in rows
        ]

    def _latest_update(self) -> LatestUpdate | None:
        row = self.db.query_one(
            '''
            SELECT u.update_id, u.update_type, u.chat_id, u.received_at,
                   c.title AS chat_title
            FROM tg_updates u
            LEFT JOIN tg_chats c ON c.chat_id = u.chat_id
            ORDER BY u.update_id DESC
            LIMIT 1
            '''
        )
        if row is None:
            return None
        return LatestUpdate(
            update_id=int(row['update_id']),
            update_type=str(row['update_type']),
            chat_id=int(row['chat_id']) if row['chat_id'] is not None else None,
            chat_title=row['chat_title'],
            received_at=parse_dt(row['received_at']),
        )

    def _polling_summary(self) -> PollingSummary:
        total_row = self.db.query_one('SELECT COUNT(*) AS cnt FROM tg_poll_runs')
        total = int(total_row['cnt']) if total_row else 0
        ok_row = self.db.query_one('SELECT COUNT(*) AS cnt FROM tg_poll_runs WHERE ok = 1')
        ok = int(ok_row['cnt']) if ok_row else 0
        last_row = self.db.query_one(
            'SELECT started_at FROM tg_poll_runs ORDER BY id DESC LIMIT 1'
        )
        ingested_row = self.db.query_one(
            'SELECT COALESCE(SUM(processed_count), 0) AS total FROM tg_poll_runs'
        )
        return PollingSummary(
            total_runs=total,
            successful_runs=ok,
            failed_runs=total - ok,
            last_run_at=parse_dt(last_row['started_at']) if last_row else None,
            updates_ingested=int(ingested_row['total']) if ingested_row else 0,
        )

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
