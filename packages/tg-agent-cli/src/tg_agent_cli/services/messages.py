from __future__ import annotations

from ..domain.models import ChatDetail, ChatSummary, MessageDetail, MessageEntity, MessageSummary
from ..store.db import Database
from .parsing import parse_dt, parse_json_field, validate_limit


class MessageQueryService:
    def __init__(self, db: Database):
        self.db = db

    def list_messages(
        self,
        *,
        chat_ref: str | None = None,
        search: str | None = None,
        media_kind: str | None = None,
        limit: int = 100,
    ) -> list[MessageSummary]:
        validate_limit(limit)
        sql = """
            SELECT m.ref, c.ref AS chat_ref, m.message_id, m.date_ts, u.ref AS from_user_ref,
                   COALESCE(m.text, m.caption) AS text_preview, m.media_kind, m.is_outbound,
                   m.reply_to_ref, m.thread_id
            FROM tg_messages m
            JOIN tg_chats c ON c.chat_id = m.chat_id
            LEFT JOIN tg_users u ON u.user_id = m.from_user_id
        """
        clauses: list[str] = []
        params: list[object] = []
        if chat_ref:
            clauses.append('c.ref = ?')
            params.append(chat_ref)
        if search:
            clauses.append('(COALESCE(m.text, "") LIKE ? OR COALESCE(m.caption, "") LIKE ?)')
            term = f'%{search}%'
            params.extend([term, term])
        if media_kind:
            clauses.append('m.media_kind = ?')
            params.append(media_kind)
        if clauses:
            sql += ' WHERE ' + ' AND '.join(clauses)
        sql += ' ORDER BY m.date_ts DESC, m.message_id DESC LIMIT ?'
        params.append(limit)
        rows = self.db.query_all(sql, tuple(params))
        return [
            MessageSummary(
                ref=row['ref'],
                chat_ref=row['chat_ref'],
                message_id=row['message_id'],
                date=parse_dt(row['date_ts']),
                from_user_ref=row['from_user_ref'],
                text_preview=row['text_preview'],
                media_kind=row['media_kind'],
                is_outbound=bool(row['is_outbound']),
                reply_to_ref=row['reply_to_ref'],
                thread_id=row['thread_id'],
            )
            for row in rows
        ]

    def get_message(self, message_ref: str) -> MessageDetail:
        row = self.db.query_one(
            """
            SELECT m.ref, c.ref AS chat_ref, m.message_id, m.date_ts, u.ref AS from_user_ref,
                   COALESCE(m.text, m.caption) AS text_preview, m.media_kind, m.is_outbound,
                   m.reply_to_ref, m.thread_id, m.text, m.caption, m.raw_message
            FROM tg_messages m
            JOIN tg_chats c ON c.chat_id = m.chat_id
            LEFT JOIN tg_users u ON u.user_id = m.from_user_id
            WHERE m.ref = ?
            """,
            (message_ref,),
        )
        if row is None:
            raise KeyError(message_ref)
        return MessageDetail(
            ref=row['ref'],
            chat_ref=row['chat_ref'],
            message_id=row['message_id'],
            date=parse_dt(row['date_ts']),
            from_user_ref=row['from_user_ref'],
            text_preview=row['text_preview'],
            media_kind=row['media_kind'],
            is_outbound=bool(row['is_outbound']),
            reply_to_ref=row['reply_to_ref'],
            thread_id=row['thread_id'],
            text=row['text'],
            caption=row['caption'],
            raw_message=parse_json_field(row['raw_message'], field_name='raw_message', record_ref=row['ref']),
        )

    def list_entities(self, message_ref: str) -> list[MessageEntity]:
        rows = self.db.query_all(
            'SELECT part, entity_type, offset, length, url, language, custom_emoji_id, user_id, raw_entity FROM tg_message_entities WHERE message_ref = ? ORDER BY id ASC',
            (message_ref,),
        )
        return [
            MessageEntity(
                part=row['part'],
                entity_type=row['entity_type'],
                offset=row['offset'],
                length=row['length'],
                url=row['url'],
                language=row['language'],
                custom_emoji_id=row['custom_emoji_id'],
                user_ref=f'user:{row["user_id"]}' if row['user_id'] is not None else None,
                raw_entity=parse_json_field(row['raw_entity'], field_name='raw_entity', record_ref=message_ref),
            )
            for row in rows
        ]

    def list_chats(self, search: str | None = None, type_filter: str | None = None, limit: int = 100) -> list[ChatSummary]:
        validate_limit(limit)
        sql = 'SELECT ref, chat_id, type, title, username, first_name, last_seen_at FROM tg_chats'
        params: list[object] = []
        clauses: list[str] = []
        if search:
            clauses.append('(title LIKE ? OR username LIKE ? OR first_name LIKE ?)')
            term = f'%{search}%'
            params.extend([term, term, term])
        if type_filter:
            clauses.append('type = ?')
            params.append(type_filter)
        if clauses:
            sql += ' WHERE ' + ' AND '.join(clauses)
        sql += ' ORDER BY last_seen_at DESC LIMIT ?'
        params.append(limit)
        rows = self.db.query_all(sql, tuple(params))
        return [
            ChatSummary(
                ref=row['ref'],
                chat_id=row['chat_id'],
                type=row['type'],
                title=row['title'],
                username=row['username'],
                first_name=row['first_name'],
                last_seen_at=parse_dt(row['last_seen_at']),
            )
            for row in rows
        ]

    def get_chat(self, chat_ref: str) -> ChatDetail:
        row = self.db.query_one(
            'SELECT ref, chat_id, type, title, username, first_name, last_seen_at, raw_chat FROM tg_chats WHERE ref = ?',
            (chat_ref,),
        )
        if row is None:
            raise KeyError(chat_ref)
        return ChatDetail(
            ref=row['ref'],
            chat_id=row['chat_id'],
            type=row['type'],
            title=row['title'],
            username=row['username'],
            first_name=row['first_name'],
            last_seen_at=parse_dt(row['last_seen_at']),
            raw_chat=parse_json_field(row['raw_chat'], field_name='raw_chat', record_ref=row['ref']) if row['raw_chat'] else None,
        )
