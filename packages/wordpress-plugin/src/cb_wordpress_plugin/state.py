from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import json
import sqlite3
from pathlib import Path
from threading import Lock, local
import time
from typing import Any, Iterator
from uuid import uuid4


_SCHEMA_INIT_LOCK = Lock()


@dataclass(frozen=True)
class PublicationClaim:
    publication_key: str
    stable_slug: str
    status: str
    owner: bool
    owner_token: str | None = None
    lease_expires_at: float | None = None
    wp_post_id: int | None = None
    recovery_required: bool = False


class PublicationStateStore:
    """Persist staged Telegram-to-WordPress publication state in SQLite."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._connection_state = local()
        with _SCHEMA_INIT_LOCK:
            self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA busy_timeout = 5000')
        return conn

    def _active_connection(self) -> sqlite3.Connection | None:
        value = getattr(self._connection_state, 'connection', None)
        return value if isinstance(value, sqlite3.Connection) else None

    def _set_active_connection(self, connection: sqlite3.Connection | None) -> None:
        self._connection_state.connection = connection

    def _connection_depth(self) -> int:
        value = getattr(self._connection_state, 'depth', 0)
        return int(value) if isinstance(value, int) else 0

    def _set_connection_depth(self, depth: int) -> None:
        self._connection_state.depth = depth

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        """Yield a reusable transactional connection for batch store work."""
        active_connection = self._active_connection()
        if active_connection is not None:
            self._set_connection_depth(self._connection_depth() + 1)
            try:
                yield active_connection
            finally:
                self._set_connection_depth(self._connection_depth() - 1)
            return

        conn = self._connect()
        self._set_active_connection(conn)
        self._set_connection_depth(1)
        try:
            with conn:
                yield conn
        finally:
            self._set_connection_depth(0)
            self._set_active_connection(None)
            conn.close()

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        """Yield a transactional connection, reusing an outer connection when present."""
        with self.connection() as conn:
            yield conn

    def _init_schema(self) -> None:
        with self._connection() as conn:
            for attempt in range(20):
                try:
                    conn.execute('PRAGMA journal_mode = WAL')
                    break
                except sqlite3.OperationalError as exc:
                    if 'locked' not in str(exc).casefold() or attempt == 19:
                        raise
                    time.sleep(0.05)
            conn.executescript(
                '''
                CREATE TABLE IF NOT EXISTS staged_publications (
                  publication_key TEXT PRIMARY KEY,
                  due_at REAL NOT NULL,
                  state_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS publication_mappings (
                  mapping_key TEXT PRIMARY KEY,
                  wp_post_id INTEGER NOT NULL,
                  created_at REAL NOT NULL,
                  updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS publication_attempts (
                  publication_key TEXT PRIMARY KEY,
                  stable_slug TEXT NOT NULL,
                  status TEXT NOT NULL,
                  owner_token TEXT,
                  lease_expires_at REAL,
                  wp_post_id INTEGER,
                  last_error TEXT,
                  created_at REAL NOT NULL,
                  updated_at REAL NOT NULL
                );

                CREATE INDEX IF NOT EXISTS ix_publication_attempts_status_lease
                  ON publication_attempts(status, lease_expires_at);

                CREATE TABLE IF NOT EXISTS publication_versions (
                  mapping_key TEXT PRIMARY KEY,
                  source_version TEXT NOT NULL,
                  updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS publication_media (
                  publication_key TEXT NOT NULL,
                  wp_media_id INTEGER NOT NULL,
                  target_post_id INTEGER,
                  status TEXT NOT NULL,
                  last_error TEXT,
                  created_at REAL NOT NULL,
                  updated_at REAL NOT NULL,
                  PRIMARY KEY (publication_key, wp_media_id)
                );

                CREATE INDEX IF NOT EXISTS ix_publication_media_cleanup
                  ON publication_media(status, target_post_id, updated_at);
                '''
            )

    def stage_payload(self, publication_key: str, payload: dict[str, Any], due_at: float) -> dict[str, Any]:
        """Insert or merge one staged media-group payload."""
        with self._connection() as conn:
            # Serialize standalone read-modify-write calls so concurrent
            # media-group arrivals do not overwrite each other. When a caller
            # already opened connection(), the outer transaction owns locking.
            if self._connection_depth() == 1:
                conn.execute('BEGIN IMMEDIATE')
            row = conn.execute(
                'SELECT state_json FROM staged_publications WHERE publication_key = ?',
                (publication_key,),
            ).fetchone()
            state = json.loads(row['state_json']) if row is not None else {'publication_key': publication_key, 'parts': []}
            raw_parts = state.get('parts', [])
            incoming_version = _payload_source_version(payload)
            existing_part = next(
                (
                    part
                    for part in raw_parts
                    if isinstance(part, dict) and _message_id(part) == _message_id(payload)
                ),
                None,
            )
            if (
                isinstance(existing_part, dict)
                and _payload_source_version(existing_part) > incoming_version
            ):
                return state
            parts = [part for part in raw_parts if isinstance(part, dict) and _message_id(part) != _message_id(payload)]
            parts.append(payload)
            parts.sort(key=lambda item: (_message_date(item), _message_id(item)))
            state['parts'] = parts
            state['due_at'] = due_at
            conn.execute(
                'INSERT INTO staged_publications (publication_key, due_at, state_json) VALUES (?, ?, ?) '
                'ON CONFLICT(publication_key) DO UPDATE SET due_at=excluded.due_at, state_json=excluded.state_json',
                (publication_key, due_at, json.dumps(state)),
            )
        return state

    def get(self, publication_key: str) -> dict[str, Any] | None:
        """Return the staged publication payload for one key, if present."""
        with self._connection() as conn:
            row = conn.execute('SELECT state_json FROM staged_publications WHERE publication_key = ?', (publication_key,)).fetchone()
        if row is None:
            return None
        return json.loads(row['state_json'])

    def due_entries(self, now_epoch: float) -> list[dict[str, Any]]:
        """Return staged publications that are ready to flush."""
        with self._connection() as conn:
            rows = conn.execute('SELECT state_json FROM staged_publications WHERE due_at <= ? ORDER BY due_at ASC', (now_epoch,)).fetchall()
        return [json.loads(row['state_json']) for row in rows]

    def delete(self, publication_key: str) -> None:
        """Delete one staged publication entry."""
        with self._connection() as conn:
            conn.execute('DELETE FROM staged_publications WHERE publication_key = ?', (publication_key,))

    def get_mapping(self, mapping_key: str) -> int | None:
        """Look up an existing WordPress post mapping by Telegram-side key."""
        with self._connection() as conn:
            row = conn.execute('SELECT wp_post_id FROM publication_mappings WHERE mapping_key = ?', (mapping_key,)).fetchone()
        if row is None:
            return None
        return int(row['wp_post_id'])

    def put_mapping(self, mapping_key: str, wp_post_id: int, now_epoch: float) -> None:
        """Persist or update the Telegram-to-WordPress mapping table."""
        with self._connection() as conn:
            self._put_mapping(conn, mapping_key, wp_post_id, now_epoch)

    def get_source_version(self, mapping_key: str) -> str | None:
        """Return the newest Telegram-side version committed for a mapping key."""
        with self._connection() as conn:
            row = conn.execute(
                'SELECT source_version FROM publication_versions WHERE mapping_key = ?',
                (mapping_key,),
            ).fetchone()
        return str(row['source_version']) if row is not None else None

    def record_uploaded_media(
        self,
        publication_key: str,
        wp_media_id: int,
        *,
        target_post_id: int | None,
        now_epoch: float,
    ) -> None:
        """Record a remote media side effect before the post write begins."""
        with self._connection() as conn:
            conn.execute(
                '''
                INSERT INTO publication_media (
                  publication_key, wp_media_id, target_post_id, status,
                  last_error, created_at, updated_at
                ) VALUES (?, ?, ?, 'pending', NULL, ?, ?)
                ON CONFLICT(publication_key, wp_media_id) DO UPDATE SET
                  target_post_id=excluded.target_post_id,
                  status='pending',
                  last_error=NULL,
                  updated_at=excluded.updated_at
                ''',
                (publication_key, wp_media_id, target_post_id, now_epoch, now_epoch),
            )

    def pending_media_ids(
        self,
        publication_key: str,
        *,
        create_only: bool = False,
    ) -> list[int]:
        sql = (
            "SELECT wp_media_id FROM publication_media "
            "WHERE publication_key = ? AND status IN ('pending', 'cleanup_failed')"
        )
        if create_only:
            sql += ' AND target_post_id IS NULL'
        sql += ' ORDER BY wp_media_id ASC'
        with self._connection() as conn:
            rows = conn.execute(sql, (publication_key,)).fetchall()
        return [int(row['wp_media_id']) for row in rows]

    def media_cleanup_candidates(
        self,
        *,
        older_than_epoch: float,
        now_epoch: float,
        limit: int,
    ) -> list[dict[str, Any]]:
        """Return old create media not protected by a live publication lease."""
        with self._connection() as conn:
            rows = conn.execute(
                '''
                SELECT pm.publication_key, pa.stable_slug,
                       MIN(pm.updated_at) AS oldest_media_at,
                       COUNT(*) AS media_count
                FROM publication_media pm
                JOIN publication_attempts pa
                  ON pa.publication_key = pm.publication_key
                WHERE pm.status IN ('pending', 'cleanup_failed')
                  AND pm.target_post_id IS NULL
                  AND pm.updated_at <= ?
                  AND NOT (
                    pa.status = 'pending'
                    AND pa.lease_expires_at IS NOT NULL
                    AND pa.lease_expires_at > ?
                  )
                GROUP BY pm.publication_key, pa.stable_slug
                ORDER BY oldest_media_at ASC
                LIMIT ?
                ''',
                (older_than_epoch, now_epoch, max(1, int(limit))),
            ).fetchall()
        return [dict(row) for row in rows]

    def mark_media_attached(
        self,
        publication_key: str,
        wp_post_id: int,
        media_ids: list[int],
        *,
        now_epoch: float,
    ) -> None:
        if not media_ids:
            return
        placeholders = ', '.join('?' for _ in media_ids)
        with self._connection() as conn:
            conn.execute(
                f'''
                UPDATE publication_media
                SET status='attached', target_post_id=?, last_error=NULL, updated_at=?
                WHERE publication_key=? AND wp_media_id IN ({placeholders})
                ''',
                (wp_post_id, now_epoch, publication_key, *media_ids),
            )

    def mark_media_deleted(
        self,
        publication_key: str,
        wp_media_id: int,
        *,
        now_epoch: float,
    ) -> None:
        with self._connection() as conn:
            conn.execute(
                '''
                UPDATE publication_media
                SET status='deleted', last_error=NULL, updated_at=?
                WHERE publication_key=? AND wp_media_id=?
                ''',
                (now_epoch, publication_key, wp_media_id),
            )

    def mark_media_cleanup_failed(
        self,
        publication_key: str,
        wp_media_id: int,
        error: str,
        *,
        now_epoch: float,
    ) -> None:
        with self._connection() as conn:
            conn.execute(
                '''
                UPDATE publication_media
                SET status='cleanup_failed', last_error=?, updated_at=?
                WHERE publication_key=? AND wp_media_id=?
                ''',
                (error, now_epoch, publication_key, wp_media_id),
            )

    @staticmethod
    def _put_mapping(
        conn: sqlite3.Connection,
        mapping_key: str,
        wp_post_id: int,
        now_epoch: float,
    ) -> None:
        conn.execute(
            'INSERT INTO publication_mappings (mapping_key, wp_post_id, created_at, updated_at) VALUES (?, ?, ?, ?) '
            'ON CONFLICT(mapping_key) DO UPDATE SET wp_post_id=excluded.wp_post_id, updated_at=excluded.updated_at',
            (mapping_key, wp_post_id, now_epoch, now_epoch),
        )

    def claim_publication(
        self,
        publication_key: str,
        stable_slug: str,
        *,
        now_epoch: float,
        lease_seconds: float,
        claim_mapped: bool = False,
    ) -> PublicationClaim:
        """Acquire or inspect the local lease guarding one remote WordPress create."""
        lease_seconds = max(1.0, float(lease_seconds))
        with self._connection() as conn:
            if self._connection_depth() == 1:
                conn.execute('BEGIN IMMEDIATE')
            mapping = conn.execute(
                'SELECT wp_post_id FROM publication_mappings WHERE mapping_key = ?',
                (publication_key,),
            ).fetchone()
            mapped_wp_post_id = int(mapping['wp_post_id']) if mapping is not None else None
            if mapping is not None and not claim_mapped:
                return PublicationClaim(
                    publication_key=publication_key,
                    stable_slug=stable_slug,
                    status='mapped',
                    owner=False,
                    wp_post_id=mapped_wp_post_id,
                )

            row = conn.execute(
                '''
                SELECT stable_slug, status, owner_token, lease_expires_at, wp_post_id
                FROM publication_attempts
                WHERE publication_key = ?
                ''',
                (publication_key,),
            ).fetchone()
            if row is not None:
                persisted_slug = str(row['stable_slug'])
                wp_post_id = int(row['wp_post_id']) if row['wp_post_id'] is not None else None
                status = str(row['status'])
                if wp_post_id is not None and (
                    status == 'remote_created'
                    or (status == 'mapped' and not claim_mapped)
                ):
                    return PublicationClaim(
                        publication_key=publication_key,
                        stable_slug=persisted_slug,
                        status=status,
                        owner=False,
                        wp_post_id=wp_post_id,
                    )
                lease_expires_at = (
                    float(row['lease_expires_at'])
                    if row['lease_expires_at'] is not None
                    else None
                )
                if status == 'pending' and lease_expires_at is not None and lease_expires_at > now_epoch:
                    return PublicationClaim(
                        publication_key=publication_key,
                        stable_slug=persisted_slug,
                        status=status,
                        owner=False,
                        owner_token=str(row['owner_token']) if row['owner_token'] else None,
                        lease_expires_at=lease_expires_at,
                        wp_post_id=wp_post_id or mapped_wp_post_id,
                    )
                stable_slug = persisted_slug

            owner_token = uuid4().hex
            lease_expires_at = now_epoch + lease_seconds
            conn.execute(
                '''
                INSERT INTO publication_attempts (
                  publication_key, stable_slug, status, owner_token,
                  lease_expires_at, wp_post_id, last_error, created_at, updated_at
                ) VALUES (?, ?, 'pending', ?, ?, ?, NULL, ?, ?)
                ON CONFLICT(publication_key) DO UPDATE SET
                  stable_slug=excluded.stable_slug,
                  status='pending',
                  owner_token=excluded.owner_token,
                  lease_expires_at=excluded.lease_expires_at,
                  last_error=NULL,
                  updated_at=excluded.updated_at
                ''',
                (
                    publication_key,
                    stable_slug,
                    owner_token,
                    lease_expires_at,
                    mapped_wp_post_id,
                    now_epoch,
                    now_epoch,
                ),
            )
            return PublicationClaim(
                publication_key=publication_key,
                stable_slug=stable_slug,
                status='pending',
                owner=True,
                owner_token=owner_token,
                lease_expires_at=lease_expires_at,
                wp_post_id=mapped_wp_post_id,
                recovery_required=row is not None and mapped_wp_post_id is None,
            )

    def mark_remote_created(
        self,
        publication_key: str,
        owner_token: str,
        wp_post_id: int,
        *,
        now_epoch: float,
    ) -> None:
        """Record the remote side effect before committing final mappings."""
        with self._connection() as conn:
            cursor = conn.execute(
                '''
                UPDATE publication_attempts
                SET status='remote_created', wp_post_id=?, lease_expires_at=NULL,
                    last_error=NULL, updated_at=?
                WHERE publication_key=? AND owner_token=? AND status='pending'
                  AND lease_expires_at IS NOT NULL AND lease_expires_at > ?
                ''',
                (
                    wp_post_id,
                    now_epoch,
                    publication_key,
                    owner_token,
                    now_epoch,
                ),
            )
            if cursor.rowcount != 1:
                raise RuntimeError(f'publication lease lost for {publication_key}')

    def mark_publication_failed(
        self,
        publication_key: str,
        owner_token: str,
        error: str,
        *,
        now_epoch: float,
    ) -> None:
        """Release a failed lease while retaining diagnostics for recovery."""
        with self._connection() as conn:
            conn.execute(
                '''
                UPDATE publication_attempts
                SET status='failed', lease_expires_at=NULL, last_error=?, updated_at=?
                WHERE publication_key=? AND owner_token=?
                ''',
                (error, now_epoch, publication_key, owner_token),
            )

    def renew_publication_claim(
        self,
        publication_key: str,
        owner_token: str,
        *,
        lease_seconds: float,
        now_epoch: float | None = None,
    ) -> bool:
        """Renew a live publication lease without reviving an expired owner."""
        current = time.time() if now_epoch is None else float(now_epoch)
        lease_expires_at = current + max(1.0, float(lease_seconds))
        with self._connection() as conn:
            cursor = conn.execute(
                '''
                UPDATE publication_attempts
                SET lease_expires_at=?, updated_at=?
                WHERE publication_key=? AND owner_token=? AND status='pending'
                  AND lease_expires_at IS NOT NULL AND lease_expires_at > ?
                ''',
                (
                    lease_expires_at,
                    current,
                    publication_key,
                    owner_token,
                    current,
                ),
            )
        return cursor.rowcount == 1

    def complete_publication(
        self,
        publication_key: str,
        stable_slug: str,
        wp_post_id: int,
        mapping_keys: list[str],
        *,
        now_epoch: float,
        mapping_versions: dict[str, str] | None = None,
        attached_media_ids: list[int] | None = None,
        owner_token: str | None = None,
    ) -> None:
        """Atomically persist all local mappings and mark the attempt complete."""
        unique_mapping_keys = list(dict.fromkeys([publication_key, *mapping_keys]))
        with self._connection() as conn:
            if self._connection_depth() == 1:
                conn.execute('BEGIN IMMEDIATE')
            claim = conn.execute(
                '''
                SELECT status, owner_token, lease_expires_at
                FROM publication_attempts
                WHERE publication_key = ?
                ''',
                (publication_key,),
            ).fetchone()
            if claim is not None and str(claim['status']) == 'pending':
                if (
                    owner_token is None
                    or str(claim['owner_token']) != owner_token
                    or claim['lease_expires_at'] is None
                    or float(claim['lease_expires_at']) <= now_epoch
                ):
                    raise RuntimeError(f'publication lease lost for {publication_key}')
            elif (
                owner_token is not None
                and claim is not None
                and claim['owner_token'] is not None
                and str(claim['owner_token']) != owner_token
            ):
                raise RuntimeError(f'publication lease lost for {publication_key}')
            for mapping_key in unique_mapping_keys:
                self._put_mapping(conn, mapping_key, wp_post_id, now_epoch)
            for mapping_key, source_version in (mapping_versions or {}).items():
                conn.execute(
                    '''
                    INSERT INTO publication_versions (mapping_key, source_version, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(mapping_key) DO UPDATE SET
                      source_version=CASE
                        WHEN excluded.source_version > publication_versions.source_version
                        THEN excluded.source_version
                        ELSE publication_versions.source_version
                      END,
                      updated_at=excluded.updated_at
                    ''',
                    (mapping_key, source_version, now_epoch),
                )
            if attached_media_ids:
                placeholders = ', '.join('?' for _ in attached_media_ids)
                conn.execute(
                    f'''
                    UPDATE publication_media
                    SET status='attached', target_post_id=?, last_error=NULL, updated_at=?
                    WHERE publication_key=? AND wp_media_id IN ({placeholders})
                    ''',
                    (
                        wp_post_id,
                        now_epoch,
                        publication_key,
                        *attached_media_ids,
                    ),
                )
            conn.execute(
                '''
                INSERT INTO publication_attempts (
                  publication_key, stable_slug, status, owner_token,
                  lease_expires_at, wp_post_id, last_error, created_at, updated_at
                ) VALUES (?, ?, 'mapped', NULL, NULL, ?, NULL, ?, ?)
                ON CONFLICT(publication_key) DO UPDATE SET
                  stable_slug=excluded.stable_slug,
                  status='mapped',
                  owner_token=NULL,
                  lease_expires_at=NULL,
                  wp_post_id=excluded.wp_post_id,
                  last_error=NULL,
                  updated_at=excluded.updated_at
                ''',
                (publication_key, stable_slug, wp_post_id, now_epoch, now_epoch),
            )

    def get_publication_attempt(self, publication_key: str) -> dict[str, Any] | None:
        """Return one publication attempt for diagnostics and recovery tests."""
        with self._connection() as conn:
            row = conn.execute(
                'SELECT * FROM publication_attempts WHERE publication_key = ?',
                (publication_key,),
            ).fetchone()
        return dict(row) if row is not None else None

    def wait_for_mapping(self, mapping_key: str, timeout_seconds: float, poll_interval_seconds: float = 0.05) -> int | None:
        """Poll for a mapping that may be written by another worker."""
        if timeout_seconds <= 0:
            return self.get_mapping(mapping_key)
        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            value = self.get_mapping(mapping_key)
            if value is not None:
                return value
            time.sleep(max(0.01, poll_interval_seconds))
        return self.get_mapping(mapping_key)

    def wait_for_publication_idle(
        self,
        publication_key: str,
        timeout_seconds: float,
        poll_interval_seconds: float = 0.05,
    ) -> bool:
        """Wait until another worker no longer owns a publication lease."""
        deadline = time.monotonic() + max(0.0, timeout_seconds)
        while True:
            attempt = self.get_publication_attempt(publication_key)
            if attempt is None or attempt.get('status') != 'pending':
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(max(0.01, poll_interval_seconds))


def _resolve_message(payload: dict[str, Any]) -> dict[str, Any]:
    for key in ('message', 'edited_message', 'channel_post', 'edited_channel_post'):
        value = payload.get(key)
        if isinstance(value, dict):
            return value
    return payload


def _message_id(payload: dict[str, Any]) -> int:
    message = _resolve_message(payload)
    return int(message.get('message_id', 0))


def _message_date(payload: dict[str, Any]) -> int:
    message = _resolve_message(payload)
    return int(message.get('date', 0))


def _payload_source_version(payload: dict[str, Any]) -> str:
    message = _resolve_message(payload)
    timestamp = int(message.get('edit_date') or message.get('date') or 0)
    update_id = int(payload.get('update_id') or 0)
    return f'{timestamp:020d}:{update_id:020d}'
