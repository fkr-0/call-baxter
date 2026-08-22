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

    assert ver(db) == Database.CURRENT_SCHEMA_VERSION == 7
    table = db.query_one(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='schedule_claims'"
    )
    assert table is not None


def test_init_schema_upgrades_v3_database_with_rule_policy_tables(tmp_path):
    db = Database(tmp_path / "s.db")
    with db.connect() as conn:
        conn.execute("PRAGMA user_version = 3")

    db.init_schema()

    assert ver(db) == Database.CURRENT_SCHEMA_VERSION == 7
    tables = {
        str(row["name"])
        for row in db.query_all(
            "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'rule_%'"
        )
    }
    assert {"rule_rate_limits", "rule_policy_outcomes"} <= tables


def test_init_schema_upgrades_v4_provenance_columns_without_inventing_history(tmp_path):
    db = Database(tmp_path / "s.db")
    with db.connect() as conn:
        conn.executescript(
            """
            CREATE TABLE events (
              id INTEGER PRIMARY KEY,
              ref TEXT NOT NULL UNIQUE,
              source TEXT NOT NULL,
              kind TEXT NOT NULL,
              subject_ref TEXT,
              occurred_at TEXT NOT NULL,
              attrs_json TEXT NOT NULL,
              raw_ref TEXT,
              trace_id TEXT,
              cancel_propagation INTEGER NOT NULL DEFAULT 0,
              received_at TEXT NOT NULL
            );
            CREATE TABLE actions (
              id INTEGER PRIMARY KEY,
              ref TEXT NOT NULL UNIQUE,
              kind TEXT NOT NULL,
              subject_ref TEXT,
              args_json TEXT NOT NULL,
              status TEXT NOT NULL,
              result_json TEXT,
              error TEXT,
              created_at TEXT NOT NULL,
              finished_at TEXT
            );
            INSERT INTO events (
              ref, source, kind, occurred_at, attrs_json, received_at
            ) VALUES (
              'evt:legacy', 'legacy', 'legacy.event',
              '2026-01-01T00:00:00+00:00', '{}', '2026-01-01T00:00:00+00:00'
            );
            INSERT INTO actions (
              ref, kind, args_json, status, created_at
            ) VALUES (
              'act:legacy', 'legacy.action', '{}', 'ok', '2026-01-01T00:00:01+00:00'
            );
            PRAGMA user_version = 4;
            """
        )

    db.init_schema()

    assert ver(db) == Database.CURRENT_SCHEMA_VERSION == 7
    event_columns = {str(row["name"]) for row in db.query_all("PRAGMA table_info(events)")}
    action_columns = {str(row["name"]) for row in db.query_all("PRAGMA table_info(actions)")}
    assert "rule_set_fingerprint" in event_columns
    assert "event_ref" in action_columns
    assert "policy_evaluator_version" in event_columns
    assert {"rule_id", "action_chain_ref", "rule_action_index"} <= action_columns
    assert db.get_event("evt:legacy")["rule_set_fingerprint"] is None  # type: ignore[index]
    assert db.get_event("evt:legacy")["policy_evaluator_version"] is None  # type: ignore[index]
    assert db.list_actions()[0]["event_ref"] is None
    assert db.list_actions()[0]["rule_id"] is None
    assert db.list_actions()[0]["action_chain_ref"] is None
    assert db.list_actions()[0]["rule_action_index"] is None
    assert db.list_actions()[0]["execution_provenance"] is None


def test_init_schema_upgrades_v5_policy_provenance_without_inventing_replay_evidence(tmp_path):
    db = Database(tmp_path / "s.db")
    with db.connect() as conn:
        conn.executescript(
            """
            CREATE TABLE events (
              id INTEGER PRIMARY KEY,
              ref TEXT NOT NULL UNIQUE,
              source TEXT NOT NULL,
              kind TEXT NOT NULL,
              subject_ref TEXT,
              occurred_at TEXT NOT NULL,
              attrs_json TEXT NOT NULL,
              raw_ref TEXT,
              trace_id TEXT,
              cancel_propagation INTEGER NOT NULL DEFAULT 0,
              received_at TEXT NOT NULL,
              rule_set_fingerprint TEXT
            );
            CREATE TABLE actions (
              id INTEGER PRIMARY KEY,
              ref TEXT NOT NULL UNIQUE,
              kind TEXT NOT NULL,
              subject_ref TEXT,
              args_json TEXT NOT NULL,
              status TEXT NOT NULL,
              result_json TEXT,
              error TEXT,
              created_at TEXT NOT NULL,
              finished_at TEXT,
              event_ref TEXT
            );
            CREATE TABLE rule_policy_outcomes (
              id INTEGER PRIMARY KEY,
              event_ref TEXT NOT NULL,
              rule_id TEXT NOT NULL,
              outcome TEXT NOT NULL,
              details_json TEXT NOT NULL,
              created_at TEXT NOT NULL
            );
            INSERT INTO events (
              ref, source, kind, occurred_at, attrs_json, received_at, rule_set_fingerprint
            ) VALUES (
              'evt:v5', 'telegram', 'telegram.callback_query.new',
              '2026-08-22T20:50:05+00:00', '{}', '2026-08-22T20:50:05+00:00',
              'sha256:legacy-phase4'
            );
            INSERT INTO actions (
              ref, kind, args_json, status, created_at, event_ref
            ) VALUES (
              'act:v5', 'log.write', '{}', 'ok', '2026-08-22T20:50:06+00:00', 'evt:v5'
            );
            INSERT INTO rule_policy_outcomes (
              event_ref, rule_id, outcome, details_json, created_at
            ) VALUES (
              'evt:v5', 'operator-confirm', 'selected', '{}', '2026-08-22T20:50:05+00:00'
            );
            PRAGMA user_version = 5;
            """
        )

    db.init_schema()

    assert ver(db) == Database.CURRENT_SCHEMA_VERSION == 7
    event = db.get_event("evt:v5")
    assert event is not None
    assert event["rule_set_fingerprint"] == "sha256:legacy-phase4"
    assert event["policy_evaluator_version"] is None
    action = db.list_actions()[0]
    assert action["event_ref"] == "evt:v5"
    assert action["rule_id"] is None
    assert action["action_chain_ref"] is None
    assert action["rule_action_index"] is None
    assert action["execution_provenance"] is None
    outcome = db.list_rule_policy_outcomes()[0]
    assert outcome["decision_input"] is None


def test_init_schema_upgrades_v6_action_execution_provenance_without_inventing_history(tmp_path):
    db = Database(tmp_path / "s.db")
    with db.connect() as conn:
        conn.executescript(
            """
            CREATE TABLE events (
              id INTEGER PRIMARY KEY, ref TEXT NOT NULL UNIQUE, source TEXT NOT NULL,
              kind TEXT NOT NULL, subject_ref TEXT, occurred_at TEXT NOT NULL,
              attrs_json TEXT NOT NULL, raw_ref TEXT, trace_id TEXT,
              cancel_propagation INTEGER NOT NULL DEFAULT 0, received_at TEXT NOT NULL,
              rule_set_fingerprint TEXT, policy_evaluator_version TEXT
            );
            CREATE TABLE actions (
              id INTEGER PRIMARY KEY, ref TEXT NOT NULL UNIQUE, kind TEXT NOT NULL,
              subject_ref TEXT, args_json TEXT NOT NULL, status TEXT NOT NULL,
              result_json TEXT, error TEXT, created_at TEXT NOT NULL, finished_at TEXT,
              event_ref TEXT, rule_id TEXT, action_chain_ref TEXT, rule_action_index INTEGER
            );
            INSERT INTO actions (
              ref, kind, args_json, status, created_at, event_ref, rule_id,
              action_chain_ref, rule_action_index
            ) VALUES (
              'act:v6', 'log.write', '{"message":"legacy"}', 'ok',
              '2026-08-22T23:00:00+00:00', 'evt:v6', 'operator-audit', 'act:v6', 3
            );
            PRAGMA user_version = 6;
            """
        )

    db.init_schema()

    assert ver(db) == Database.CURRENT_SCHEMA_VERSION == 7
    columns = {str(row["name"]) for row in db.query_all("PRAGMA table_info(actions)")}
    assert "execution_provenance_json" in columns
    action = db.list_actions()[0]
    assert action["rule_id"] == "operator-audit"
    assert action["action_chain_ref"] == "act:v6"
    assert action["rule_action_index"] == 3
    assert action["execution_provenance"] is None
