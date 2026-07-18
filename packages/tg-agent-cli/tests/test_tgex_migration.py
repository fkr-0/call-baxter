from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from tg_agent_cli.migrations.tgex import inspect_tgex_history, migrate_tgex_history
from tg_agent_cli.store.db import Database


def _legacy_database(path: Path) -> None:
    update = {
        "update_id": 41,
        "channel_post": {
            "message_id": 7,
            "date": 1_720_000_000,
            "text": "legacy history",
            "chat": {"id": -1001, "type": "channel", "title": "Legacy"},
        },
    }
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript(
            """
            CREATE TABLE telegram_interactions (
              id INTEGER PRIMARY KEY,
              update_id INTEGER UNIQUE,
              kind TEXT,
              chat_id INTEGER,
              chat_type TEXT,
              message_id INTEGER,
              text TEXT,
              status TEXT,
              error TEXT,
              raw_update JSON,
              received_at TEXT,
              processed_at TEXT,
              source TEXT
            );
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
              route_execution_id INTEGER,
              route_name TEXT,
              handler_name TEXT,
              ok INTEGER,
              result JSON,
              error TEXT,
              started_at TEXT,
              finished_at TEXT,
              duration_ms INTEGER
            );
            """
        )
        conn.execute(
            "INSERT INTO telegram_interactions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                1,
                41,
                "channel_post",
                -1001,
                "channel",
                7,
                "legacy history",
                "processed",
                None,
                json.dumps(update),
                "2026-01-02T03:04:05+00:00",
                "2026-01-02T03:04:06+00:00",
                "webhook",
            ),
        )
        conn.execute(
            "INSERT INTO route_executions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                10,
                41,
                -1001,
                "channel",
                json.dumps(update),
                json.dumps(["wordpress"]),
                "processed",
                None,
                "2026-01-02T03:04:05+00:00",
                "webhook",
            ),
        )
        conn.execute(
            "INSERT INTO handler_executions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                20,
                10,
                "wordpress",
                "publish",
                1,
                json.dumps({"post_id": 99}),
                None,
                "2026-01-02T03:04:05+00:00",
                "2026-01-02T03:04:06+00:00",
                1000,
            ),
        )
        conn.commit()


def test_tgex_history_dry_run_and_import_are_idempotent(tmp_path: Path) -> None:
    source = tmp_path / "legacy.db"
    _legacy_database(source)
    target = Database(tmp_path / "target.db")

    inventory = inspect_tgex_history(source, target_db=target)
    assert inventory.detected is True
    assert inventory.pending_interactions == 1
    assert inventory.pending_routes == 1
    assert inventory.pending_handlers == 1

    dry_run = migrate_tgex_history(source, target, dry_run=True)
    assert dry_run.imported_interactions == 0
    assert not target.path.exists()

    report = migrate_tgex_history(source, target)
    assert report.ok is True
    assert report.imported_interactions == 1
    assert report.imported_routes == 1
    assert report.imported_handlers == 1
    assert report.pending_interactions == 0

    update = target.query_one(
        "SELECT update_id, status, received_at, processed_at, source FROM tg_updates"
    )
    assert update is not None
    assert dict(update) == {
        "update_id": 41,
        "status": "processed",
        "received_at": "2026-01-02T03:04:05+00:00",
        "processed_at": "2026-01-02T03:04:06+00:00",
        "source": "webhook",
    }
    route = target.query_one(
        "SELECT event_kind, matched_routes, subject_ref FROM tg_route_executions"
    )
    assert route is not None
    assert route["event_kind"] == "telegram.channel_post.new"
    assert json.loads(route["matched_routes"]) == ["wordpress"]
    assert str(route["subject_ref"]).startswith("msg:")
    handler = target.query_one(
        "SELECT route_name, handler_name, ok, result FROM tg_handler_executions"
    )
    assert handler is not None
    assert handler["route_name"] == "wordpress"
    assert handler["handler_name"] == "publish"
    assert handler["ok"] == 1
    assert json.loads(handler["result"])["post_id"] == 99

    repeated = migrate_tgex_history(source, target)
    assert repeated.imported_interactions == 0
    assert repeated.imported_routes == 0
    assert repeated.imported_handlers == 0
    assert target.table_count("tg_legacy_imports") == 3


def test_tgex_history_can_import_from_same_database_without_table_collision(tmp_path: Path) -> None:
    path = tmp_path / "combined.db"
    _legacy_database(path)
    target = Database(path)

    report = migrate_tgex_history(path, target)

    assert report.imported_interactions == 1
    assert target.table_count("tg_updates") == 1
    assert target.table_count("tg_route_executions") == 1
    with closing(sqlite3.connect(path)) as conn:
        legacy_count = conn.execute("SELECT COUNT(*) FROM route_executions").fetchone()[0]
    assert legacy_count == 1


def test_non_tgex_database_is_reported_without_mutation(tmp_path: Path) -> None:
    source = tmp_path / "not-tgex.db"
    source.touch()
    target = Database(tmp_path / "target.db")

    report = migrate_tgex_history(source, target)

    assert report.detected is False
    assert report.ok is False
    assert not target.path.exists()
