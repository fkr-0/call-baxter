from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from ..config import resolve_database_path
from ..refs import make_action_ref


class Database:
    CURRENT_SCHEMA_VERSION = 2

    def __init__(self, database_url: str | Path):
        self.path = resolve_database_path(str(database_url))
        self.path.parent.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def init_schema(self) -> None:
        schema_path = Path(__file__).with_name("schema.sql")
        with self.connect() as conn:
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
        row_id = self.execute(
            """
            INSERT INTO tg_actions (ref, bot_id, action_kind, subject_ref, request, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            ("pending", bot_id, action_kind, subject_ref, json.dumps(request), self.now()),
        )
        ref = make_action_ref(row_id)
        self.execute("UPDATE tg_actions SET ref = ? WHERE id = ?", (ref, row_id))
        return ref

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
