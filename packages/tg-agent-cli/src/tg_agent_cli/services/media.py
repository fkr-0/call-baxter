from __future__ import annotations

import json
from datetime import datetime

from ..domain.models import MediaAssetDetail, MediaAssetSummary
from ..store.db import Database


def _parse_dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


class MediaQueryService:
    def __init__(self, db: Database):
        self.db = db

    def list_media(
        self,
        *,
        message_ref: str | None = None,
        chat_ref: str | None = None,
        media_kind: str | None = None,
        download_status: str | None = None,
        limit: int = 100,
    ) -> list[MediaAssetSummary]:
        sql = """
            SELECT mm.ref, mm.message_ref, mm.media_kind, mm.telegram_file_id,
                   mm.telegram_file_unique_id, mm.file_name, mm.mime_type,
                   mm.size_bytes, mm.storage_mode, mm.download_status,
                   mm.local_path, mm.created_at
            FROM tg_message_media mm
            JOIN tg_messages m ON m.ref = mm.message_ref
            JOIN tg_chats c ON c.chat_id = m.chat_id
        """
        clauses: list[str] = []
        params: list[object] = []
        if message_ref:
            clauses.append('mm.message_ref = ?')
            params.append(message_ref)
        if chat_ref:
            clauses.append('c.ref = ?')
            params.append(chat_ref)
        if media_kind:
            clauses.append('mm.media_kind = ?')
            params.append(media_kind)
        if download_status:
            clauses.append('mm.download_status = ?')
            params.append(download_status)
        if clauses:
            sql += ' WHERE ' + ' AND '.join(clauses)
        sql += ' ORDER BY mm.created_at DESC, mm.id DESC LIMIT ?'
        params.append(limit)
        rows = self.db.query_all(sql, tuple(params))
        return [
            MediaAssetSummary(
                ref=row['ref'],
                message_ref=row['message_ref'],
                media_kind=row['media_kind'],
                telegram_file_id=row['telegram_file_id'],
                telegram_file_unique_id=row['telegram_file_unique_id'],
                file_name=row['file_name'],
                mime_type=row['mime_type'],
                size_bytes=row['size_bytes'],
                storage_mode=row['storage_mode'],
                download_status=row['download_status'],
                local_path=row['local_path'],
                created_at=_parse_dt(row['created_at']),
            )
            for row in rows
        ]

    def get_media(self, media_ref: str) -> MediaAssetDetail:
        row = self.db.query_one(
            """
            SELECT ref, message_ref, media_kind, telegram_file_id, telegram_file_unique_id,
                   file_name, mime_type, size_bytes, width, height, duration_seconds,
                   storage_mode, download_status, local_path, download_error,
                   raw_media, content_blob, created_at
            FROM tg_message_media
            WHERE ref = ?
            """,
            (media_ref,),
        )
        if row is None:
            raise KeyError(media_ref)
        blob = row['content_blob']
        return MediaAssetDetail(
            ref=row['ref'],
            message_ref=row['message_ref'],
            media_kind=row['media_kind'],
            telegram_file_id=row['telegram_file_id'],
            telegram_file_unique_id=row['telegram_file_unique_id'],
            file_name=row['file_name'],
            mime_type=row['mime_type'],
            size_bytes=row['size_bytes'],
            width=row['width'],
            height=row['height'],
            duration_seconds=row['duration_seconds'],
            storage_mode=row['storage_mode'],
            download_status=row['download_status'],
            local_path=row['local_path'],
            download_error=row['download_error'],
            raw_media=json.loads(row['raw_media']),
            content_size=len(blob) if blob is not None else None,
            created_at=_parse_dt(row['created_at']),
        )
