from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator
from uuid import uuid4

from ..refs import make_action_ref, make_event_ref


class Database:
    CURRENT_SCHEMA_VERSION = 2

    def __init__(self, database_url: str | Path):
        self.path = Path(database_url).expanduser().resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA busy_timeout = 5000')
        conn.execute('PRAGMA journal_mode = WAL')
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_schema(self) -> None:
        schema = Path(__file__).with_name('schema.sql').read_text(encoding='utf-8')
        with self.connect() as conn:
            version_row = conn.execute('PRAGMA user_version').fetchone()
            existing_version = int(version_row[0]) if version_row is not None else 0
            if existing_version > self.CURRENT_SCHEMA_VERSION:
                raise RuntimeError(
                    f'database schema version {existing_version} is newer than supported '
                    f'version {self.CURRENT_SCHEMA_VERSION}'
                )
            conn.executescript(schema)
            conn.execute(f'PRAGMA user_version = {self.CURRENT_SCHEMA_VERSION}')

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> int:
        with self.connect() as conn:
            cur = conn.execute(sql, params)
            return int(cur.lastrowid) if cur.lastrowid is not None else 0

    def query_all(self, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        with self.connect() as conn:
            return list(conn.execute(sql, params).fetchall())

    def query_one(self, sql: str, params: tuple[Any, ...] = ()) -> sqlite3.Row | None:
        with self.connect() as conn:
            return conn.execute(sql, params).fetchone()

    def now(self) -> str:
        return datetime.now(timezone.utc).isoformat()

    def record_event(self, source: str, kind: str, subject_ref: str | None, occurred_at: str, attrs: dict[str, Any], raw_ref: str | None, trace_id: str | None, cancel_propagation: bool = False) -> str:
        pending_ref = f'pending-{uuid4()}'
        row_id = self.execute(
            'INSERT INTO events (ref, source, kind, subject_ref, occurred_at, attrs_json, raw_ref, trace_id, cancel_propagation, received_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
            (pending_ref, source, kind, subject_ref, occurred_at, json.dumps(attrs), raw_ref, trace_id, 1 if cancel_propagation else 0, self.now()),
        )
        ref = make_event_ref(row_id)
        self.execute('UPDATE events SET ref = ? WHERE id = ?', (ref, row_id))
        return ref

    def list_events(self, kind: str | None = None) -> list[dict[str, Any]]:
        sql = 'SELECT * FROM events'
        params: tuple[Any, ...] = ()
        if kind is not None:
            sql += ' WHERE kind = ?'
            params = (kind,)
        sql += ' ORDER BY id ASC'
        rows = self.query_all(sql, params)
        return [
            {
                'ref': row['ref'],
                'source': row['source'],
                'kind': row['kind'],
                'subject_ref': row['subject_ref'],
                'occurred_at': row['occurred_at'],
                'attrs': json.loads(row['attrs_json']),
                'cancel_propagation': bool(row['cancel_propagation']),
            }
            for row in rows
        ]

    def record_action(self, kind: str, subject_ref: str | None, args: dict[str, Any]) -> str:
        pending_ref = f'pending-{uuid4()}'
        row_id = self.execute(
            'INSERT INTO actions (ref, kind, subject_ref, args_json, status, created_at) VALUES (?, ?, ?, ?, ?, ?)',
            (pending_ref, kind, subject_ref, json.dumps(args), 'running', self.now()),
        )
        ref = make_action_ref(row_id)
        self.execute('UPDATE actions SET ref = ? WHERE id = ?', (ref, row_id))
        return ref

    def finish_action(self, ref: str, status: str, result: dict[str, Any] | None = None, error: str | None = None) -> None:
        self.execute(
            'UPDATE actions SET status = ?, result_json = ?, error = ?, finished_at = ? WHERE ref = ?',
            (status, json.dumps(result) if result is not None else None, error, self.now(), ref),
        )

    def list_actions(self, kind: str | None = None) -> list[dict[str, Any]]:
        sql = 'SELECT * FROM actions'
        params: tuple[Any, ...] = ()
        if kind is not None:
            sql += ' WHERE kind = ?'
            params = (kind,)
        sql += ' ORDER BY id ASC'
        rows = self.query_all(sql, params)
        return [
            {
                'ref': row['ref'],
                'kind': row['kind'],
                'subject_ref': row['subject_ref'],
                'status': row['status'],
                'args': json.loads(row['args_json']),
                'result': json.loads(row['result_json']) if row['result_json'] else None,
                'error': row['error'],
            }
            for row in rows
        ]

    def upsert_schedule(self, name: str, poller: str, interval_seconds: int, enabled: bool, config: dict[str, Any]) -> None:
        now = self.now()
        self.execute(
            '''
            INSERT INTO schedules (name, poller, interval_seconds, enabled, config_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(name) DO UPDATE SET
              poller=excluded.poller,
              interval_seconds=excluded.interval_seconds,
              enabled=excluded.enabled,
              config_json=excluded.config_json,
              updated_at=excluded.updated_at
            ''',
            (name, poller, interval_seconds, 1 if enabled else 0, json.dumps(config), now, now),
        )

    def list_schedules(self) -> list[dict[str, Any]]:
        rows = self.query_all('SELECT * FROM schedules ORDER BY name ASC')
        return [
            {
                'name': row['name'],
                'poller': row['poller'],
                'interval_seconds': row['interval_seconds'],
                'enabled': bool(row['enabled']),
                'config': json.loads(row['config_json']),
                'last_run_at': row['last_run_at'],
            }
            for row in rows
        ]

    def due_schedules(self, now_iso: str) -> list[dict[str, Any]]:
        now = datetime.fromisoformat(now_iso)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        rows = self.query_all('SELECT * FROM schedules WHERE enabled = 1 ORDER BY name ASC')
        due: list[dict[str, Any]] = []
        for row in rows:
            last_run_at = row['last_run_at']
            if last_run_at is not None:
                last_run = datetime.fromisoformat(last_run_at)
                if last_run.tzinfo is None:
                    last_run = last_run.replace(tzinfo=timezone.utc)
                elapsed = (now - last_run).total_seconds()
                if elapsed < int(row['interval_seconds']):
                    continue
            due.append(
                {
                    'name': row['name'],
                    'poller': row['poller'],
                    'interval_seconds': row['interval_seconds'],
                    'enabled': bool(row['enabled']),
                    'config': json.loads(row['config_json']),
                }
            )
        return due

    def mark_schedule_run(self, name: str) -> None:
        self.execute('UPDATE schedules SET last_run_at = ?, updated_at = ? WHERE name = ?', (self.now(), self.now(), name))

    def get_plugin_state(self, namespace: str, state_key: str, default: Any = None) -> Any:
        row = self.query_one(
            'SELECT value_json FROM plugin_state WHERE namespace = ? AND state_key = ?',
            (namespace, state_key),
        )
        if row is None:
            return default
        return json.loads(row['value_json'])

    def set_plugin_state(self, namespace: str, state_key: str, value: Any) -> None:
        now = self.now()
        self.execute(
            '''
            INSERT INTO plugin_state (namespace, state_key, value_json, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(namespace, state_key) DO UPDATE SET
              value_json=excluded.value_json,
              updated_at=excluded.updated_at
            ''',
            (namespace, state_key, json.dumps(value), now),
        )

    def prune_history(
        self,
        *,
        now_iso: str,
        event_retention_days: int | None,
        action_retention_days: int | None,
    ) -> dict[str, int]:
        now = datetime.fromisoformat(now_iso)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        events_deleted = 0
        actions_deleted = 0
        with self.connect() as conn:
            if event_retention_days is not None:
                cutoff = (now - timedelta(days=event_retention_days)).isoformat()
                events_deleted = conn.execute('DELETE FROM events WHERE received_at < ?', (cutoff,)).rowcount
            if action_retention_days is not None:
                cutoff = (now - timedelta(days=action_retention_days)).isoformat()
                actions_deleted = conn.execute('DELETE FROM actions WHERE created_at < ?', (cutoff,)).rowcount
        return {'events_deleted': int(events_deleted), 'actions_deleted': int(actions_deleted)}

    _ALLOWED_TABLES = frozenset({'events', 'actions', 'schedules', 'plugin_state'})

    def table_count(self, table: str) -> int:
        if table not in self._ALLOWED_TABLES:
            raise ValueError(f'unknown table: {table!r}')
        row = self.query_one(f'SELECT COUNT(*) AS count FROM {table}')
        if row is None:
            return 0
        return int(row['count'])
