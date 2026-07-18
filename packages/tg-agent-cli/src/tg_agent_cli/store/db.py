from __future__ import annotations

import json
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Lock, local
from typing import Any, Iterator
from uuid import uuid4

from ..config import resolve_database_path
from ..refs import make_action_ref


_SCHEMA_INIT_LOCK = Lock()


def _enable_wal(conn: sqlite3.Connection) -> None:
    for attempt in range(20):
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            return
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc).casefold() or attempt == 19:
                raise
            time.sleep(0.05)


class Database:
    CURRENT_SCHEMA_VERSION = 3

    def __init__(self, database_url: str | Path):
        self.path = resolve_database_path(str(database_url))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._connection_state = local()

    def _new_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn

    def _active_connection(self) -> sqlite3.Connection | None:
        value = getattr(self._connection_state, "connection", None)
        return value if isinstance(value, sqlite3.Connection) else None

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        active = self._active_connection()
        if active is not None:
            yield active
            return
        conn = self._new_connection()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Run nested database helper calls in one atomic SQLite transaction."""
        active = self._active_connection()
        if active is not None:
            yield active
            return
        conn = self._new_connection()
        self._connection_state.connection = conn
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            self._connection_state.connection = None
            conn.close()

    def init_schema(self) -> None:
        schema_path = Path(__file__).with_name("schema.sql")
        with _SCHEMA_INIT_LOCK:
            with self.connect() as conn:
                _enable_wal(conn)
                version_row = conn.execute("PRAGMA user_version").fetchone()
                existing_version = int(version_row[0]) if version_row is not None else 0
                if existing_version > self.CURRENT_SCHEMA_VERSION:
                    raise RuntimeError(
                        f"database schema version {existing_version} is newer than supported "
                        f"version {self.CURRENT_SCHEMA_VERSION}"
                    )
                if existing_version < 2:
                    self._migrate_execution_table_names(conn)
                conn.executescript(schema_path.read_text(encoding="utf-8"))
                conn.execute(f"PRAGMA user_version = {self.CURRENT_SCHEMA_VERSION}")

    @staticmethod
    def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
        rows = conn.execute(f'PRAGMA table_info("{table}")').fetchall()
        return {str(row["name"]) for row in rows}

    @classmethod
    def _migrate_execution_table_names(cls, conn: sqlite3.Connection) -> None:
        """Rename pre-0.5 tg-agent audit tables without touching TGEX tables.

        TGEX also owns tables named route_executions and handler_executions, but
        with a different schema. Only the old tg-agent schema contains
        tg_update_row_id/event_kind/subject_ref, so the migration is deliberately
        gated on those columns.
        """
        route_columns = cls._table_columns(conn, "route_executions")
        handler_columns = cls._table_columns(conn, "handler_executions")
        old_tg_agent_route_columns = {"tg_update_row_id", "subject_ref", "event_kind"}
        old_tg_agent_handler_columns = {"route_execution_id", "route_name", "handler_name"}
        route_is_old_tg_agent = old_tg_agent_route_columns <= route_columns
        if route_is_old_tg_agent and not cls._table_columns(conn, "tg_route_executions"):
            conn.execute("ALTER TABLE route_executions RENAME TO tg_route_executions")
        if (
            route_is_old_tg_agent
            and old_tg_agent_handler_columns <= handler_columns
            and not cls._table_columns(conn, "tg_handler_executions")
        ):
            conn.execute("ALTER TABLE handler_executions RENAME TO tg_handler_executions")

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> int:
        with self.connect() as conn:
            cur = conn.execute(sql, params)
            return int(cur.lastrowid) if cur.lastrowid is not None else 0

    def query_all(self, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        with self.connect() as conn:
            cur = conn.execute(sql, params)
            return list(cur.fetchall())

    def query_one(self, sql: str, params: tuple[Any, ...] = ()) -> sqlite3.Row | None:
        with self.connect() as conn:
            cur = conn.execute(sql, params)
            return cur.fetchone()

    def now(self) -> str:
        return datetime.now(timezone.utc).isoformat()

    def ensure_bot(self, bot_ref: str, token_hint: str | None = None) -> int:
        label = bot_ref.split(":", 1)[1] if ":" in bot_ref else bot_ref
        now = self.now()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO tg_bots (bot_ref, label, token_hint, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(bot_ref) DO UPDATE SET
                  token_hint=excluded.token_hint,
                  updated_at=excluded.updated_at
                """,
                (bot_ref, label, token_hint, now, now),
            )
            row = conn.execute("SELECT id FROM tg_bots WHERE bot_ref = ?", (bot_ref,)).fetchone()
            assert row is not None
            return int(row["id"])

    def record_webhook_snapshot(self, bot_id: int, payload: dict[str, Any]) -> None:
        self.execute(
            """
            INSERT INTO tg_webhook_snapshots (
              bot_id, url, has_custom_certificate, pending_update_count,
              last_error_date, last_error_message, max_connections, ip_address,
              allowed_updates, captured_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                bot_id,
                payload.get("url"),
                1 if payload.get("has_custom_certificate") else 0,
                payload.get("pending_update_count", 0),
                payload.get("last_error_date"),
                payload.get("last_error_message"),
                payload.get("max_connections"),
                payload.get("ip_address"),
                json.dumps(payload.get("allowed_updates", [])),
                self.now(),
            ),
        )

    def record_action(
        self, bot_id: int, action_kind: str, subject_ref: str | None, request: dict[str, Any]
    ) -> str:
        with self.connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO tg_actions (ref, bot_id, action_kind, subject_ref, request, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (f"pending-{uuid4()}", bot_id, action_kind, subject_ref, json.dumps(request), self.now()),
            )
            if cursor.lastrowid is None:
                raise RuntimeError('action insert did not return a row id')
            row_id = int(cursor.lastrowid)
            ref = make_action_ref(row_id)
            conn.execute("UPDATE tg_actions SET ref = ? WHERE id = ?", (ref, row_id))
        return ref

    def record_poll_run(self, schedule_name: str | None, started_at: str) -> tuple[int, str]:
        """Create a poll run and assign its stable reference atomically."""
        with self.connect() as conn:
            cursor = conn.execute(
                'INSERT INTO tg_poll_runs (ref, schedule_name, ok, update_refs, processed_count, started_at) VALUES (?, ?, ?, ?, ?, ?)',
                (f'pending-{uuid4()}', schedule_name, 0, json.dumps([]), 0, started_at),
            )
            if cursor.lastrowid is None:
                raise RuntimeError('poll run insert did not return a row id')
            row_id = int(cursor.lastrowid)
            ref = make_action_ref(f'poll-{row_id}')
            conn.execute('UPDATE tg_poll_runs SET ref = ? WHERE id = ?', (ref, row_id))
        return row_id, ref

    def try_claim_poll_schedule(
        self,
        name: str,
        *,
        now_iso: str,
        lease_seconds: float,
    ) -> str | None:
        """Atomically claim a due Telegram poll schedule across processes."""
        now = datetime.fromisoformat(now_iso)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        owner_token = uuid4().hex
        lease_expires_at = (now + timedelta(seconds=max(1.0, lease_seconds))).isoformat()
        with self.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            schedule = conn.execute(
                'SELECT enabled, next_run_at FROM tg_poll_schedules WHERE name = ?',
                (name,),
            ).fetchone()
            if schedule is None or not bool(schedule['enabled']):
                return None
            next_run_at = schedule['next_run_at']
            if next_run_at is not None:
                due_at = datetime.fromisoformat(str(next_run_at))
                if due_at.tzinfo is None:
                    due_at = due_at.replace(tzinfo=timezone.utc)
                if due_at > now:
                    return None
            claim = conn.execute(
                'SELECT lease_expires_at FROM tg_poll_schedule_claims WHERE schedule_name = ?',
                (name,),
            ).fetchone()
            if claim is not None:
                claim_until = datetime.fromisoformat(str(claim['lease_expires_at']))
                if claim_until.tzinfo is None:
                    claim_until = claim_until.replace(tzinfo=timezone.utc)
                if claim_until > now:
                    return None
            conn.execute(
                '''
                INSERT INTO tg_poll_schedule_claims (
                  schedule_name, owner_token, lease_expires_at, claimed_at
                ) VALUES (?, ?, ?, ?)
                ON CONFLICT(schedule_name) DO UPDATE SET
                  owner_token=excluded.owner_token,
                  lease_expires_at=excluded.lease_expires_at,
                  claimed_at=excluded.claimed_at
                ''',
                (name, owner_token, lease_expires_at, now.isoformat()),
            )
        return owner_token

    def finish_poll_schedule(
        self,
        name: str,
        owner_token: str,
        *,
        last_offset: int | None,
        last_run_at: str,
        next_run_at: str,
    ) -> bool:
        """Persist poll progress only when the caller still owns the schedule lease."""
        with self.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            claim = conn.execute(
                '''
                SELECT owner_token, lease_expires_at
                FROM tg_poll_schedule_claims
                WHERE schedule_name = ?
                ''',
                (name,),
            ).fetchone()
            if claim is None or str(claim['owner_token']) != owner_token:
                return False
            lease_until = datetime.fromisoformat(str(claim['lease_expires_at']))
            completed = datetime.fromisoformat(last_run_at)
            if lease_until.tzinfo is None:
                lease_until = lease_until.replace(tzinfo=timezone.utc)
            if completed.tzinfo is None:
                completed = completed.replace(tzinfo=timezone.utc)
            if lease_until <= completed:
                return False
            conn.execute(
                '''
                UPDATE tg_poll_schedules
                SET last_offset = ?, last_run_at = ?, next_run_at = ?, updated_at = ?
                WHERE name = ?
                ''',
                (last_offset, last_run_at, next_run_at, last_run_at, name),
            )
            conn.execute(
                'DELETE FROM tg_poll_schedule_claims WHERE schedule_name = ? AND owner_token = ?',
                (name, owner_token),
            )
        return True

    def renew_poll_schedule_claim(
        self,
        name: str,
        owner_token: str,
        *,
        lease_seconds: float,
        now_iso: str | None = None,
    ) -> bool:
        """Extend a live poll-schedule lease without reviving an expired owner."""
        now = datetime.fromisoformat(now_iso) if now_iso is not None else datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        lease_expires_at = (now + timedelta(seconds=max(1.0, lease_seconds))).isoformat()
        with self.connect() as conn:
            cursor = conn.execute(
                '''
                UPDATE tg_poll_schedule_claims
                SET lease_expires_at = ?
                WHERE schedule_name = ? AND owner_token = ? AND lease_expires_at > ?
                ''',
                (lease_expires_at, name, owner_token, now.isoformat()),
            )
        return cursor.rowcount == 1

    def release_poll_schedule(self, name: str, owner_token: str) -> None:
        self.execute(
            'DELETE FROM tg_poll_schedule_claims WHERE schedule_name = ? AND owner_token = ?',
            (name, owner_token),
        )

    def finish_action(
        self, ref: str, ok: bool, response: dict[str, Any] | None = None, error: str | None = None
    ) -> None:
        self.execute(
            "UPDATE tg_actions SET ok = ?, response = ?, error = ?, finished_at = ? WHERE ref = ?",
            (
                1 if ok else 0,
                json.dumps(response) if response is not None else None,
                error,
                self.now(),
                ref,
            ),
        )

    _ALLOWED_TABLES = frozenset(
        {
            "tg_handler_executions",
            "tg_legacy_imports",
            "tg_route_executions",
            "tg_actions",
            "tg_bots",
            "tg_callback_queries",
            "tg_chats",
            "tg_message_entities",
            "tg_message_media",
            "tg_message_reactions",
            "tg_messages",
            "tg_poll_runs",
            "tg_poll_schedule_claims",
            "tg_poll_schedules",
            "tg_updates",
            "tg_users",
            "tg_webhook_snapshots",
        }
    )

    def table_count(self, table: str) -> int:
        if table not in self._ALLOWED_TABLES:
            raise ValueError(f"unknown table: {table!r}")
        row = self.query_one(f"SELECT COUNT(*) AS count FROM {table}")
        if row is None:
            return 0
        return int(row["count"])
