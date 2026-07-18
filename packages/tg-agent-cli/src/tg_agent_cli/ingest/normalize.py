from __future__ import annotations

import json
import hashlib
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Literal
from uuid import uuid4

from ..api.client import TelegramBotApi
from ..config import resolve_media_path
from ..refs import (
    make_callback_ref,
    make_chat_ref,
    make_media_ref,
    make_message_ref,
    make_update_ref,
    make_user_ref,
)
from ..store.db import Database

MESSAGE_KEYS = (
    'message',
    'edited_message',
    'channel_post',
    'edited_channel_post',
    'business_message',
    'edited_business_message',
)
MEDIA_KEYS = ('photo', 'video', 'document', 'audio', 'voice', 'sticker', 'animation')
StorageMode = Literal['skip', 'file', 'blob']


def normalize_storage_mode(value: str) -> StorageMode:
    if value == 'skip':
        return 'skip'
    if value == 'file':
        return 'file'
    if value == 'blob':
        return 'blob'
    raise ValueError(f"unsupported media storage mode: {value}")


@dataclass(frozen=True)
class MediaPolicy:
    storage_mode: StorageMode = 'file'
    base_dir: Path | None = None

    def resolved_base_dir(self) -> Path | None:
        if self.storage_mode != 'file':
            return None
        if self.base_dir is None:
            return resolve_media_path('~/.local/share/tg-agent-cli/media')
        return resolve_media_path(self.base_dir)


@dataclass(frozen=True)
class NormalizedMedia:
    media_kind: str
    ordinal: int
    telegram_file_id: str | None
    telegram_file_unique_id: str | None
    file_name: str | None
    mime_type: str | None
    size_bytes: int | None
    width: int | None
    height: int | None
    duration_seconds: int | None
    raw_media: dict[str, Any]


DownloadStatus = Literal['pending', 'downloaded', 'failed', 'skipped']


@dataclass(frozen=True)
class PreparedMedia:
    media: NormalizedMedia
    storage_mode: StorageMode
    download_status: DownloadStatus
    local_path: str | None = None
    temporary_path: Path | None = None
    content_blob: bytes | None = None
    download_error: str | None = None


@dataclass(frozen=True)
class FinalizedMediaFile:
    path: Path
    device: int
    inode: int


def _ts(value: int | None) -> str | None:
    if value is None:
        return None
    return datetime.fromtimestamp(value, tz=timezone.utc).isoformat()


def _detect_update_type(update: dict[str, Any]) -> str:
    for key in (
        'message',
        'edited_message',
        'channel_post',
        'edited_channel_post',
        'business_message',
        'edited_business_message',
        'callback_query',
        'message_reaction',
        'message_reaction_count',
        'chat_member',
        'my_chat_member',
    ):
        if key in update:
            return key
    return 'unknown'


def _extract_chat(payload: dict[str, Any] | None) -> dict[str, Any] | None:
    if payload is None:
        return None
    return payload.get('chat')


def _extract_message(payload: dict[str, Any] | None) -> dict[str, Any] | None:
    if payload is None:
        return None
    if 'message_id' in payload:
        return payload
    message = payload.get('message')
    return message if isinstance(message, dict) else None


def _upsert_chat(db: Database, chat: dict[str, Any], now: str) -> None:
    db.execute(
        """
        INSERT INTO tg_chats (
          chat_id, ref, type, title, username, first_name, last_name,
          is_forum, is_direct_messages, raw_chat, first_seen_at, last_seen_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(chat_id) DO UPDATE SET
          type=excluded.type,
          title=excluded.title,
          username=excluded.username,
          first_name=excluded.first_name,
          last_name=excluded.last_name,
          is_forum=excluded.is_forum,
          is_direct_messages=excluded.is_direct_messages,
          raw_chat=excluded.raw_chat,
          last_seen_at=excluded.last_seen_at
        """,
        (
            chat['id'],
            make_chat_ref(chat['id']),
            chat.get('type', 'private'),
            chat.get('title'),
            chat.get('username'),
            chat.get('first_name'),
            chat.get('last_name'),
            1 if chat.get('is_forum') else 0,
            1 if chat.get('is_direct_messages') else 0,
            json.dumps(chat),
            now,
            now,
        ),
    )


def _upsert_user(db: Database, user: dict[str, Any], now: str) -> None:
    db.execute(
        """
        INSERT INTO tg_users (
          user_id, ref, is_bot, first_name, last_name, username, language_code,
          raw_user, first_seen_at, last_seen_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(user_id) DO UPDATE SET
          is_bot=excluded.is_bot,
          first_name=excluded.first_name,
          last_name=excluded.last_name,
          username=excluded.username,
          language_code=excluded.language_code,
          raw_user=excluded.raw_user,
          last_seen_at=excluded.last_seen_at
        """,
        (
            user['id'],
            make_user_ref(user['id']),
            1 if user.get('is_bot') else 0,
            user.get('first_name', ''),
            user.get('last_name'),
            user.get('username'),
            user.get('language_code'),
            json.dumps(user),
            now,
            now,
        ),
    )


def _guess_media_kind(message: dict[str, Any]) -> str | None:
    media_items = _extract_media_items(message)
    if media_items:
        return media_items[0].media_kind
    if message.get('text'):
        return 'text'
    return None


def _extract_file_id(message: dict[str, Any]) -> str | None:
    media_items = _extract_media_items(message)
    return media_items[0].telegram_file_id if media_items else None


def _extract_file_unique_id(message: dict[str, Any]) -> str | None:
    media_items = _extract_media_items(message)
    return media_items[0].telegram_file_unique_id if media_items else None


def _safe_media_filename(file_name: str | None, file_path: str, file_id: str) -> str:
    """Return a single safe path component for Telegram-provided media names."""
    candidate = file_name or PurePosixPath(file_path.replace('\\', '/')).name
    candidate = PurePosixPath(str(candidate).replace('\\', '/')).name
    candidate = candidate.replace('\x00', '').strip()
    if candidate in {'', '.', '..'}:
        return f'{file_id}.bin'
    return candidate


def _replace_entities(db: Database, message_ref: str, part: str, entities: Any) -> None:
    db.execute('DELETE FROM tg_message_entities WHERE message_ref = ? AND part = ?', (message_ref, part))
    if not isinstance(entities, list):
        return
    for entity in entities:
        db.execute(
            """
            INSERT INTO tg_message_entities (
              message_ref, part, entity_type, offset, length, url, language,
              custom_emoji_id, user_id, raw_entity
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                message_ref,
                part,
                entity.get('type', 'unknown'),
                entity.get('offset', 0),
                entity.get('length', 0),
                entity.get('url'),
                entity.get('language'),
                entity.get('custom_emoji_id'),
                entity.get('user', {}).get('id') if isinstance(entity.get('user'), dict) else None,
                json.dumps(entity),
            ),
        )


def _extract_media_items(message: dict[str, Any]) -> list[NormalizedMedia]:
    items: list[NormalizedMedia] = []
    for key in ('document', 'audio', 'voice', 'sticker', 'video', 'animation'):
        value = message.get(key)
        if isinstance(value, dict) and value.get('file_id'):
            items.append(
                NormalizedMedia(
                    media_kind=key,
                    ordinal=len(items),
                    telegram_file_id=value.get('file_id'),
                    telegram_file_unique_id=value.get('file_unique_id'),
                    file_name=value.get('file_name'),
                    mime_type=value.get('mime_type'),
                    size_bytes=value.get('file_size'),
                    width=value.get('width'),
                    height=value.get('height'),
                    duration_seconds=value.get('duration'),
                    raw_media=value,
                )
            )
    photo = message.get('photo')
    if isinstance(photo, list) and photo:
        best = None
        for candidate in photo:
            if not isinstance(candidate, dict):
                continue
            if best is None or candidate.get('file_size', 0) >= best.get('file_size', 0):
                best = candidate
        if isinstance(best, dict) and best.get('file_id'):
            items.append(
                NormalizedMedia(
                    media_kind='photo',
                    ordinal=len(items),
                    telegram_file_id=best.get('file_id'),
                    telegram_file_unique_id=best.get('file_unique_id'),
                    file_name=None,
                    mime_type='image/jpeg',
                    size_bytes=best.get('file_size'),
                    width=best.get('width'),
                    height=best.get('height'),
                    duration_seconds=None,
                    raw_media=best,
                )
            )
    return items


def _upsert_message(
    db: Database,
    message: dict[str, Any],
    kind: str,
    update_row_id: int | None,
    now: str,
) -> tuple[str, bool]:
    chat = message['chat']
    chat_id = chat['id']
    message_id = message['message_id']
    from_user = message.get('from')
    if isinstance(from_user, dict):
        _upsert_user(db, from_user, now)
        from_user_id = from_user['id']
    else:
        from_user_id = None
    reply_to = message.get('reply_to_message')
    reply_to_ref = None
    if isinstance(reply_to, dict) and 'chat' in reply_to and 'message_id' in reply_to:
        reply_to_ref = make_message_ref(reply_to['chat']['id'], reply_to['message_id'])
    message_ref = make_message_ref(chat_id, message_id)
    db.execute(
        """
        INSERT INTO tg_messages (
          ref, chat_id, message_id, update_row_id, kind, date_ts, edit_date_ts,
          from_user_id, sender_chat_id, author_signature, text, caption, media_kind,
          file_id, file_unique_id, thread_id, reply_to_ref, external_reply_json,
          forward_origin_json, is_outbound, raw_message, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(chat_id, message_id) DO UPDATE SET
          update_row_id=excluded.update_row_id,
          kind=excluded.kind,
          date_ts=excluded.date_ts,
          edit_date_ts=excluded.edit_date_ts,
          from_user_id=excluded.from_user_id,
          sender_chat_id=excluded.sender_chat_id,
          author_signature=excluded.author_signature,
          text=excluded.text,
          caption=excluded.caption,
          media_kind=excluded.media_kind,
          file_id=excluded.file_id,
          file_unique_id=excluded.file_unique_id,
          thread_id=excluded.thread_id,
          reply_to_ref=excluded.reply_to_ref,
          external_reply_json=excluded.external_reply_json,
          forward_origin_json=excluded.forward_origin_json,
          is_outbound=excluded.is_outbound,
          raw_message=excluded.raw_message,
          updated_at=excluded.updated_at
        WHERE COALESCE(excluded.edit_date_ts, excluded.date_ts, '') >=
              COALESCE(tg_messages.edit_date_ts, tg_messages.date_ts, '')
        """,
        (
            message_ref,
            chat_id,
            message_id,
            update_row_id,
            kind,
            _ts(message.get('date')),
            _ts(message.get('edit_date')),
            from_user_id,
            message.get('sender_chat', {}).get('id') if isinstance(message.get('sender_chat'), dict) else None,
            message.get('author_signature'),
            message.get('text'),
            message.get('caption'),
            _guess_media_kind(message),
            _extract_file_id(message),
            _extract_file_unique_id(message),
            message.get('message_thread_id'),
            reply_to_ref,
            json.dumps(message.get('external_reply')) if message.get('external_reply') else None,
            json.dumps(message.get('forward_origin')) if message.get('forward_origin') else None,
            1 if message.get('from', {}).get('is_bot') else 0,
            json.dumps(message),
            now,
            now,
        ),
    )
    current = db.query_one(
        'SELECT update_row_id FROM tg_messages WHERE chat_id = ? AND message_id = ?',
        (chat_id, message_id),
    )
    accepted = current is not None and current['update_row_id'] == update_row_id
    if accepted:
        _replace_entities(db, message_ref, 'text', message.get('entities'))
        _replace_entities(db, message_ref, 'caption', message.get('caption_entities'))
    return message_ref, accepted


def _prepare_media_payloads(
    *,
    db: Database,
    message_ref: str,
    message: dict[str, Any],
    api: TelegramBotApi | None,
    media_policy: MediaPolicy,
) -> list[PreparedMedia]:
    prepared: list[PreparedMedia] = []
    for media in _extract_media_items(message):
        storage_mode = media_policy.storage_mode
        download_status: DownloadStatus = 'pending'
        local_path: str | None = None
        temporary_path: Path | None = None
        content_blob: bytes | None = None
        download_error: str | None = None

        if not media.telegram_file_id or storage_mode == 'skip':
            download_status = 'skipped' if storage_mode == 'skip' else 'pending'
        elif api is None:
            download_status = 'pending'
        else:
            try:
                file_info = api.get_file(media.telegram_file_id)
                file_path = str(file_info['file_path'])
                if storage_mode == 'blob':
                    content_blob = api.download_file_bytes(file_path)
                elif storage_mode == 'file':
                    base_dir = media_policy.resolved_base_dir()
                    assert base_dir is not None
                    filename = _safe_media_filename(
                        media.file_name,
                        file_path,
                        media.telegram_file_id,
                    )
                    identity = media.telegram_file_unique_id or media.telegram_file_id
                    identity_dir = hashlib.sha256(identity.encode('utf-8')).hexdigest()[:16]
                    target = (
                        base_dir
                        / message_ref.replace(':', '_').replace('/', '_')
                        / identity_dir
                        / f'{media.ordinal:02d}-{filename}'
                    )
                    target.parent.mkdir(parents=True, exist_ok=True)
                    local_path = str(target)
                    committed_cache = target.exists() and db.query_one(
                        'SELECT 1 FROM tg_message_media WHERE local_path = ? LIMIT 1',
                        (local_path,),
                    ) is not None
                    if not committed_cache:
                        temporary_path = target.with_name(
                            f'.{target.name}.{uuid4().hex}.part'
                        )
                        temporary_path.write_bytes(api.download_file_bytes(file_path))
                download_status = 'downloaded'
            except Exception as exc:  # pragma: no cover - defensive remote path
                download_status = 'failed'
                download_error = str(exc)
                if temporary_path is not None:
                    temporary_path.unlink(missing_ok=True)
                    temporary_path = None

        prepared.append(
            PreparedMedia(
                media=media,
                storage_mode=storage_mode,
                download_status=download_status,
                local_path=local_path,
                temporary_path=temporary_path,
                content_blob=content_blob,
                download_error=download_error,
            )
        )
    return prepared


def _store_media_payload(
    db: Database,
    *,
    message_ref: str,
    prepared: PreparedMedia,
    now: str,
    created_files: list[FinalizedMediaFile],
) -> None:
    media = prepared.media
    if prepared.temporary_path is not None and prepared.local_path is not None:
        target = Path(prepared.local_path)
        prepared.temporary_path.replace(target)
        stat = target.stat()
        created_files.append(
            FinalizedMediaFile(path=target, device=stat.st_dev, inode=stat.st_ino)
        )

    row_id = db.execute(
        """
        INSERT INTO tg_message_media (
          ref, message_ref, media_kind, ordinal, telegram_file_id, telegram_file_unique_id,
          file_name, mime_type, size_bytes, width, height, duration_seconds,
          storage_mode, download_status, local_path, content_blob, download_error,
          raw_media, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            'pending',
            message_ref,
            media.media_kind,
            media.ordinal,
            media.telegram_file_id,
            media.telegram_file_unique_id,
            media.file_name,
            media.mime_type,
            media.size_bytes,
            media.width,
            media.height,
            media.duration_seconds,
            prepared.storage_mode,
            prepared.download_status,
            prepared.local_path,
            prepared.content_blob,
            prepared.download_error,
            json.dumps(media.raw_media),
            now,
            now,
        ),
    )
    db.execute('UPDATE tg_message_media SET ref = ? WHERE id = ?', (make_media_ref(row_id), row_id))


def _replace_media(
    db: Database,
    *,
    message_ref: str,
    prepared_media: list[PreparedMedia],
    now: str,
    created_files: list[FinalizedMediaFile],
) -> list[str]:
    old_rows = db.query_all(
        'SELECT local_path FROM tg_message_media WHERE message_ref = ? AND local_path IS NOT NULL',
        (message_ref,),
    )
    db.execute('DELETE FROM tg_message_media WHERE message_ref = ?', (message_ref,))
    for prepared in prepared_media:
        _store_media_payload(
            db,
            message_ref=message_ref,
            prepared=prepared,
            now=now,
            created_files=created_files,
        )
    return [str(row['local_path']) for row in old_rows]


def _message_would_be_accepted(db: Database, message: dict[str, Any]) -> bool:
    chat = message.get('chat')
    if not isinstance(chat, dict) or 'id' not in chat or 'message_id' not in message:
        return False
    row = db.query_one(
        'SELECT date_ts, edit_date_ts FROM tg_messages WHERE chat_id = ? AND message_id = ?',
        (chat['id'], message['message_id']),
    )
    if row is None:
        return True
    incoming = _ts(message.get('edit_date')) or _ts(message.get('date')) or ''
    current = str(row['edit_date_ts'] or row['date_ts'] or '')
    return incoming >= current


def _cleanup_prepared_media(
    db: Database,
    prepared_media: list[PreparedMedia],
    created_files: list[FinalizedMediaFile],
) -> None:
    for prepared in prepared_media:
        if prepared.temporary_path is not None:
            with suppress(OSError):
                prepared.temporary_path.unlink(missing_ok=True)
    _cleanup_finalized_media_files(db, created_files)


def _cleanup_finalized_media_files(
    db: Database,
    finalized_files: list[FinalizedMediaFile],
) -> None:
    for finalized in finalized_files:
        try:
            still_referenced = db.query_one(
                'SELECT 1 FROM tg_message_media WHERE local_path = ? LIMIT 1',
                (str(finalized.path),),
            )
        except Exception:
            continue
        if still_referenced is not None:
            continue
        try:
            current = finalized.path.stat()
        except OSError:
            continue
        if current.st_dev != finalized.device or current.st_ino != finalized.inode:
            continue
        with suppress(OSError):
            finalized.path.unlink(missing_ok=True)
        for parent in (finalized.path.parent, finalized.path.parent.parent):
            try:
                parent.rmdir()
            except OSError:
                break


def _cleanup_obsolete_media_files(db: Database, paths: list[str]) -> None:
    for raw_path in dict.fromkeys(paths):
        try:
            still_referenced = db.query_one(
                'SELECT 1 FROM tg_message_media WHERE local_path = ? LIMIT 1',
                (raw_path,),
            )
        except Exception:
            # Cleanup is best effort. Never delete a file when reference state
            # cannot be verified, and never report a committed ingest as failed
            # merely because post-commit housekeeping encountered a DB outage.
            continue
        if still_referenced is None:
            path = Path(raw_path)
            with suppress(OSError):
                path.unlink(missing_ok=True)
            for parent in (path.parent, path.parent.parent):
                try:
                    parent.rmdir()
                except OSError:
                    break


def ingest_update(
    db: Database,
    bot_ref: str,
    source: str,
    update: dict[str, Any],
    *,
    api: TelegramBotApi | None = None,
    media_policy: MediaPolicy | None = None,
) -> str:
    media_policy = media_policy or MediaPolicy()
    now = db.now()
    update_type = _detect_update_type(update)
    message_like = None
    for key in MESSAGE_KEYS:
        if key in update:
            message_like = update[key]
            break
    if update_type == 'callback_query':
        message_like = _extract_message(update.get('callback_query'))
    elif update_type in {'message_reaction', 'message_reaction_count'}:
        reaction = update[update_type]
        message_like = {'chat': reaction['chat'], 'message_id': reaction['message_id']}

    prepared_media: list[PreparedMedia] = []
    if isinstance(message_like, dict) and _message_would_be_accepted(db, message_like):
        chat_value = message_like.get('chat')
        if isinstance(chat_value, dict) and 'id' in chat_value and 'message_id' in message_like:
            prepared_media = _prepare_media_payloads(
                db=db,
                message_ref=make_message_ref(chat_value['id'], message_like['message_id']),
                message=message_like,
                api=api,
                media_policy=media_policy,
            )

    created_files: list[FinalizedMediaFile] = []
    obsolete_paths: list[str] = []
    try:
        with db.transaction():
            ref, obsolete_paths = _persist_update(
                db,
                bot_ref=bot_ref,
                source=source,
                update=update,
                update_type=update_type,
                message_like=message_like,
                prepared_media=prepared_media,
                now=now,
                created_files=created_files,
            )
    except Exception:
        _cleanup_prepared_media(db, prepared_media, created_files)
        raise
    for prepared in prepared_media:
        if prepared.temporary_path is not None:
            with suppress(OSError):
                prepared.temporary_path.unlink(missing_ok=True)
    _cleanup_obsolete_media_files(db, obsolete_paths)
    return ref


def _persist_update(
    db: Database,
    *,
    bot_ref: str,
    source: str,
    update: dict[str, Any],
    update_type: str,
    message_like: dict[str, Any] | None,
    prepared_media: list[PreparedMedia],
    now: str,
    created_files: list[FinalizedMediaFile],
) -> tuple[str, list[str]]:
    bot_id = db.ensure_bot(bot_ref)
    obsolete_paths: list[str] = []

    chat = _extract_chat(message_like)
    update_id = update.get('update_id')
    ref = make_update_ref(update_id if update_id is not None else now.replace(':', '-'))
    chat_id = chat.get('id') if isinstance(chat, dict) else None
    message_id = message_like.get('message_id') if isinstance(message_like, dict) else None

    existing_row = None
    if update_id is not None:
        existing_row = db.query_one(
            'SELECT id FROM tg_updates WHERE bot_id = ? AND update_id = ?',
            (bot_id, update_id),
        )

    if existing_row is not None:
        update_row_id = int(existing_row['id'])
        db.execute(
            """
            UPDATE tg_updates
            SET ref = ?, source = ?, update_type = ?, status = ?, chat_id = ?,
                message_id = ?, raw_update = ?, received_at = ?, processed_at = ?, error = ?
            WHERE id = ?
            """,
            (
                ref,
                source,
                update_type,
                'normalized',
                chat_id,
                message_id,
                json.dumps(update),
                now,
                now,
                None,
                update_row_id,
            ),
        )
    else:
        update_row_id = db.execute(
            """
            INSERT INTO tg_updates (
              bot_id, update_id, ref, source, update_type, status, chat_id,
              message_id, raw_update, received_at, processed_at, error
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                bot_id,
                update_id,
                ref,
                source,
                update_type,
                'normalized',
                chat_id,
                message_id,
                json.dumps(update),
                now,
                now,
                None,
            ),
        )

    if isinstance(chat, dict):
        _upsert_chat(db, chat, now)

    if update_type in MESSAGE_KEYS and isinstance(message_like, dict):
        message_ref, accepted = _upsert_message(db, message_like, update_type, update_row_id, now)
        if accepted:
            obsolete_paths.extend(
                _replace_media(
                    db,
                    message_ref=message_ref,
                    prepared_media=prepared_media,
                    now=now,
                    created_files=created_files,
                )
            )
    elif update_type == 'callback_query':
        callback = update['callback_query']
        from_user = callback.get('from')
        if isinstance(from_user, dict):
            _upsert_user(db, from_user, now)
            from_user_id = from_user['id']
        else:
            from_user_id = None
        if isinstance(message_like, dict) and 'chat' in message_like:
            _upsert_chat(db, message_like['chat'], now)
            message_ref, accepted = _upsert_message(db, message_like, 'message', update_row_id, now)
            if accepted:
                obsolete_paths.extend(
                    _replace_media(
                        db,
                        message_ref=message_ref,
                        prepared_media=prepared_media,
                        now=now,
                        created_files=created_files,
                    )
                )
        else:
            message_ref = None
        db.execute(
            """
            INSERT OR REPLACE INTO tg_callback_queries (
              ref, callback_query_id, update_row_id, from_user_id, chat_instance,
              message_ref, inline_message_id, data, game_short_name, answered,
              answered_at, raw_callback, received_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                make_callback_ref(callback['id']),
                callback['id'],
                update_row_id,
                from_user_id,
                callback.get('chat_instance'),
                message_ref,
                callback.get('inline_message_id'),
                callback.get('data'),
                callback.get('game_short_name'),
                0,
                None,
                json.dumps(callback),
                now,
            ),
        )
    elif update_type in {'message_reaction', 'message_reaction_count'}:
        reaction = update[update_type]
        actor = reaction.get('user') if isinstance(reaction.get('user'), dict) else None
        if actor:
            _upsert_user(db, actor, now)
            actor_user_id = actor['id']
        else:
            actor_user_id = None
        if not isinstance(chat, dict) or 'id' not in chat or 'message_id' not in reaction:
            return ref, obsolete_paths
        _upsert_chat(db, chat, now)
        message_ref = make_message_ref(chat['id'], reaction['message_id'])
        db.execute(
            """
            INSERT INTO tg_message_reactions (
              update_row_id, message_ref, actor_user_id, actor_chat_id, date_ts,
              old_reaction, new_reaction, raw_reaction
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                update_row_id,
                message_ref,
                actor_user_id,
                reaction.get('actor_chat', {}).get('id') if isinstance(reaction.get('actor_chat'), dict) else None,
                _ts(reaction.get('date')) or now,
                json.dumps(reaction.get('old_reaction', [])),
                json.dumps(reaction.get('new_reaction', [])),
                json.dumps(reaction),
            ),
        )

    return ref, obsolete_paths
