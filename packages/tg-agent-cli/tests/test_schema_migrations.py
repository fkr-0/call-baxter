from __future__ import annotations

import pytest

from tg_agent_cli.store.db import Database


def _user_version(db: Database) -> int:
    row = db.query_one("PRAGMA user_version")
    assert row is not None
    return int(row[0])


def test_init_schema_stamps_current_user_version(tmp_path):
    db = Database(tmp_path / "state.db")

    db.init_schema()

    assert _user_version(db) == Database.CURRENT_SCHEMA_VERSION


def test_init_schema_is_idempotent_and_preserves_existing_bot(tmp_path):
    db = Database(tmp_path / "state.db")
    db.init_schema()
    bot_id = db.ensure_bot("bot:main", token_hint="configured")

    db.init_schema()

    assert _user_version(db) == Database.CURRENT_SCHEMA_VERSION
    assert db.ensure_bot("bot:main", token_hint="configured") == bot_id
    assert db.table_count("tg_bots") == 1


def test_init_schema_rejects_future_user_version(tmp_path):
    db = Database(tmp_path / "state.db")
    db.init_schema()
    db.execute("PRAGMA user_version = 999")

    with pytest.raises(RuntimeError):
        db.init_schema()


def test_init_schema_upgrades_v2_database_with_poll_schedule_claims(tmp_path):
    db = Database(tmp_path / "state.db")
    with db.connect() as conn:
        conn.executescript(
            """
            CREATE TABLE tg_poll_schedules (
              id INTEGER PRIMARY KEY,
              name TEXT NOT NULL UNIQUE,
              enabled INTEGER NOT NULL DEFAULT 1,
              interval_seconds INTEGER NOT NULL,
              timeout_seconds INTEGER NOT NULL DEFAULT 20,
              limit_count INTEGER NOT NULL DEFAULT 100,
              allowed_updates TEXT NOT NULL,
              hook_names TEXT NOT NULL,
              source TEXT NOT NULL DEFAULT 'poll',
              last_offset INTEGER,
              last_run_at TEXT,
              next_run_at TEXT,
              created_at TEXT NOT NULL,
              updated_at TEXT NOT NULL
            );
            PRAGMA user_version = 2;
            """
        )

    db.init_schema()

    assert _user_version(db) == 3
    table = db.query_one(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='tg_poll_schedule_claims'"
    )
    assert table is not None


def test_init_schema_renames_pre_05_tg_agent_execution_tables(tmp_path):
    db = Database(tmp_path / "state.db")
    with db.connect() as conn:
        conn.executescript(
            """
            CREATE TABLE route_executions (
              id INTEGER PRIMARY KEY,
              tg_update_row_id INTEGER,
              subject_ref TEXT,
              event_kind TEXT,
              matched_routes TEXT NOT NULL,
              overall_status TEXT NOT NULL,
              error TEXT,
              received_at TEXT NOT NULL,
              source TEXT,
              raw_update TEXT NOT NULL
            );
            CREATE TABLE handler_executions (
              id INTEGER PRIMARY KEY,
              route_execution_id INTEGER NOT NULL,
              route_name TEXT NOT NULL,
              handler_name TEXT NOT NULL,
              ok INTEGER NOT NULL,
              result TEXT,
              error TEXT,
              started_at TEXT NOT NULL,
              finished_at TEXT NOT NULL,
              duration_ms INTEGER
            );
            INSERT INTO route_executions VALUES
              (1, NULL, 'message:1:2', 'telegram.message.new', '[]', 'processed', NULL,
               '2026-01-01T00:00:00+00:00', 'test', '{}');
            INSERT INTO handler_executions VALUES
              (1, 1, 'rule', 'handler', 1, '{}', NULL,
               '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:01+00:00', 1000);
            PRAGMA user_version = 1;
            """
        )

    db.init_schema()

    assert db.table_count("tg_route_executions") == 1
    assert db.table_count("tg_handler_executions") == 1
    assert (
        db.query_one(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='route_executions'"
        )
        is None
    )


def test_init_schema_preserves_tgex_execution_tables_and_creates_prefixed_tables(tmp_path):
    db = Database(tmp_path / "state.db")
    with db.connect() as conn:
        conn.executescript(
            """
            CREATE TABLE route_executions (
              id INTEGER PRIMARY KEY,
              update_id INTEGER,
              chat_id INTEGER,
              chat_type TEXT,
              raw_update JSON,
              matched_routes JSON,
              overall_status TEXT,
              error TEXT,
              received_at TEXT,
              source TEXT
            );
            CREATE TABLE handler_executions (
              id INTEGER PRIMARY KEY,
              route_execution_id INTEGER NOT NULL,
              route_name TEXT NOT NULL,
              handler_name TEXT NOT NULL,
              ok INTEGER NOT NULL,
              result JSON,
              error TEXT,
              started_at TEXT,
              finished_at TEXT,
              duration_ms INTEGER
            );
            INSERT INTO route_executions VALUES
              (1, 42, -1001, 'channel', '{}', '[]', 'processed', NULL,
               '2026-01-01T00:00:00+00:00', 'webhook');
            PRAGMA user_version = 0;
            """
        )

    db.init_schema()

    legacy = db.query_one("SELECT update_id FROM route_executions WHERE id = 1")
    assert legacy is not None and legacy["update_id"] == 42
    assert db.table_count("tg_route_executions") == 0
    assert db.table_count("tg_handler_executions") == 0
