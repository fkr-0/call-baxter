from __future__ import annotations

import json
from datetime import datetime

from ..domain.models import CallbackQueryDetail, CallbackQuerySummary
from ..refs import make_user_ref
from ..store.db import Database


def _parse_dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


class CallbackQueryService:
    def __init__(self, db: Database):
        self.db = db

    def list_callbacks(self, *, message_ref: str | None = None, answered: bool | None = None, limit: int = 100) -> list[CallbackQuerySummary]:
        sql = 'SELECT ref, message_ref, from_user_id, data, answered, received_at FROM tg_callback_queries'
        clauses: list[str] = []
        params: list[object] = []
        if message_ref:
            clauses.append('message_ref = ?')
            params.append(message_ref)
        if answered is not None:
            clauses.append('answered = ?')
            params.append(1 if answered else 0)
        if clauses:
            sql += ' WHERE ' + ' AND '.join(clauses)
        sql += ' ORDER BY received_at DESC LIMIT ?'
        params.append(limit)
        rows = self.db.query_all(sql, tuple(params))
        return [
            CallbackQuerySummary(
                ref=row['ref'],
                message_ref=row['message_ref'],
                from_user_ref=make_user_ref(row['from_user_id']) if row['from_user_id'] is not None else None,
                data=row['data'],
                answered=bool(row['answered']),
                received_at=_parse_dt(row['received_at']),
            )
            for row in rows
        ]

    def get_callback(self, callback_ref: str) -> CallbackQueryDetail:
        row = self.db.query_one(
            """
            SELECT ref, callback_query_id, from_user_id, message_ref, inline_message_id,
                   chat_instance, data, game_short_name, answered, answered_at,
                   raw_callback, received_at
            FROM tg_callback_queries
            WHERE ref = ?
            """,
            (callback_ref,),
        )
        if row is None:
            raise KeyError(callback_ref)
        return CallbackQueryDetail(
            ref=row['ref'],
            callback_query_id=row['callback_query_id'],
            from_user_ref=make_user_ref(row['from_user_id']) if row['from_user_id'] is not None else None,
            message_ref=row['message_ref'],
            inline_message_id=row['inline_message_id'],
            chat_instance=row['chat_instance'],
            data=row['data'],
            game_short_name=row['game_short_name'],
            answered=bool(row['answered']),
            answered_at=_parse_dt(row['answered_at']),
            received_at=_parse_dt(row['received_at']),
            raw_callback=json.loads(row['raw_callback']),
        )
