from __future__ import annotations

import json
from datetime import datetime

from ..domain.models import UpdateDetail, UpdateSummary
from ..store.db import Database


def _parse_dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


class UpdateQueryService:
    def __init__(self, db: Database):
        self.db = db

    def list_updates(
        self,
        *,
        kind: str | None = None,
        source: str | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> list[UpdateSummary]:
        sql = 'SELECT ref, update_id, update_type, status, chat_id, message_id, received_at FROM tg_updates'
        clauses: list[str] = []
        params: list[object] = []
        if kind:
            clauses.append('update_type = ?')
            params.append(kind)
        if source:
            clauses.append('source = ?')
            params.append(source)
        if status:
            clauses.append('status = ?')
            params.append(status)
        if clauses:
            sql += ' WHERE ' + ' AND '.join(clauses)
        sql += ' ORDER BY received_at DESC LIMIT ?'
        params.append(limit)
        rows = self.db.query_all(sql, tuple(params))
        return [
            UpdateSummary(
                ref=row['ref'],
                update_id=row['update_id'],
                update_type=row['update_type'],
                status=row['status'],
                chat_id=row['chat_id'],
                message_id=row['message_id'],
                received_at=_parse_dt(row['received_at']),
            )
            for row in rows
        ]

    def get_update(self, update_ref: str) -> UpdateDetail:
        row = self.db.query_one(
            'SELECT ref, update_id, update_type, status, chat_id, message_id, received_at, raw_update, error FROM tg_updates WHERE ref = ?',
            (update_ref,),
        )
        if row is None:
            raise KeyError(update_ref)
        return UpdateDetail(
            ref=row['ref'],
            update_id=row['update_id'],
            update_type=row['update_type'],
            status=row['status'],
            chat_id=row['chat_id'],
            message_id=row['message_id'],
            received_at=_parse_dt(row['received_at']),
            raw_update=json.loads(row['raw_update']),
            error=row['error'],
        )
