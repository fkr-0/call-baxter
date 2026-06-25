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
