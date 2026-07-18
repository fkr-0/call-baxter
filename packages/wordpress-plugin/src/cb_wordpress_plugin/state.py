from __future__ import annotations

from contextlib import contextmanager
import json
import sqlite3
from pathlib import Path
from threading import local
import time
from typing import Any, Iterator


class PublicationStateStore:
    """Persist staged Telegram-to-WordPress publication state in SQLite."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._connection_state = local()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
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
            conn.execute(
                'INSERT INTO publication_mappings (mapping_key, wp_post_id, created_at, updated_at) VALUES (?, ?, ?, ?) '
                'ON CONFLICT(mapping_key) DO UPDATE SET wp_post_id=excluded.wp_post_id, updated_at=excluded.updated_at',
                (mapping_key, wp_post_id, now_epoch, now_epoch),
            )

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
