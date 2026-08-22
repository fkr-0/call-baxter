from __future__ import annotations

import pytest
from call_baxter.store.db import Database


def ver(db: Database) -> int:
    row = db.query_one("PRAGMA user_version")
    assert row is not None
    return int(row[0])


def test_init_schema_stamps_current_user_version(tmp_path):
    db = Database(tmp_path / "s.db")
    db.init_schema()
    assert ver(db) == Database.CURRENT_SCHEMA_VERSION


def test_init_schema_is_idempotent_and_preserves_existing_events(tmp_path):
    db = Database(tmp_path / "s.db")
    db.init_schema()
    ref = db.record_event("test", "test.event", "subject:1", db.now(), {"ok": True}, None, "trace-1")
    db.init_schema()
    assert ver(db) == Database.CURRENT_SCHEMA_VERSION
    assert [e["ref"] for e in db.list_events()] == [ref]


def test_init_schema_rejects_future_user_version(tmp_path):
    db = Database(tmp_path / "s.db")
    db.init_schema()
    db.execute("PRAGMA user_version = 999")
    with pytest.raises(RuntimeError):
        db.init_schema()


def test_init_schema_upgrades_v2_database_with_schedule_claims(tmp_path):
    db = Database(tmp_path / "s.db")
    with db.connect() as conn:
        conn.executescript(
            """
            CREATE TABLE schedules (
              id INTEGER PRIMARY KEY,
              name TEXT NOT NULL UNIQUE,
              poller TEXT NOT NULL,
              interval_seconds INTEGER NOT NULL,
              enabled INTEGER NOT NULL DEFAULT 1,
              config_json TEXT NOT NULL,
              last_run_at TEXT,
              created_at TEXT NOT NULL,
              updated_at TEXT NOT NULL
            );
            PRAGMA user_version = 2;
            """
        )

    db.init_schema()

    assert ver(db) == 4
    table = db.query_one(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='schedule_claims'"
    )
    assert table is not None


def test_init_schema_upgrades_v3_database_with_rule_policy_tables(tmp_path):
    db = Database(tmp_path / "s.db")
    with db.connect() as conn:
        conn.execute("PRAGMA user_version = 3")

    db.init_schema()

    assert ver(db) == 4
    tables = {
        str(row["name"])
        for row in db.query_all(
            "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'rule_%'"
        )
    }
    assert {"rule_rate_limits", "rule_policy_outcomes"} <= tables
