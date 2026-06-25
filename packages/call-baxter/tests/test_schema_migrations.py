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
