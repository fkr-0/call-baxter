from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Iterator

from ..config import resolve_database_path
from ..ingest.normalize import MediaPolicy, ingest_update
from ..store.db import Database

_INTERACTION_COLUMNS = {
    "id",
    "update_id",
    "status",
    "raw_update",
    "received_at",
    "processed_at",
    "source",
}
_ROUTE_COLUMNS = {
    "id",
    "update_id",
    "raw_update",
    "matched_routes",
    "overall_status",
    "received_at",
    "source",
}
_HANDLER_COLUMNS = {
    "id",
    "route_execution_id",
    "route_name",
    "handler_name",
    "ok",
    "started_at",
    "finished_at",
}


@dataclass
class TgexHistoryReport:
    source_database: str
    detected: bool = False
    dry_run: bool = False
    total_interactions: int = 0
    pending_interactions: int = 0
    imported_interactions: int = 0
    linked_existing_interactions: int = 0
    invalid_interactions: int = 0
    total_routes: int = 0
    pending_routes: int = 0
    imported_routes: int = 0
    total_handlers: int = 0
    pending_handlers: int = 0
    imported_handlers: int = 0
    skipped_tracked: int = 0
    skipped_unmapped_handlers: int = 0

    @property
    def ok(self) -> bool:
        return (
            self.detected and self.invalid_interactions == 0 and self.skipped_unmapped_handlers == 0
        )

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "ok": self.ok}


def _source_path(database_url: str | Path) -> Path:
    return resolve_database_path(str(database_url))


@contextmanager
def _connect(path: Path) -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    rows = conn.execute(f'PRAGMA table_info("{table}")').fetchall()
    return {str(row["name"]) for row in rows}


def _table_count(conn: sqlite3.Connection, table: str) -> int:
    row = conn.execute(f'SELECT COUNT(*) AS count FROM "{table}"').fetchone()
    return int(row["count"]) if row is not None else 0


def _tracking_available(db: Database) -> bool:
    row = db.query_one(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='tg_legacy_imports'"
    )
    return row is not None


def _tracked_count(db: Database, source_kind: str) -> int:
    if not db.path.exists() or not _tracking_available(db):
        return 0
    row = db.query_one(
        "SELECT COUNT(*) AS count FROM tg_legacy_imports WHERE source_kind = ?",
        (source_kind,),
    )
    return int(row["count"]) if row is not None else 0


def inspect_tgex_history(
    source_database: str | Path,
    *,
    target_db: Database | None = None,
) -> TgexHistoryReport:
    path = _source_path(source_database)
    report = TgexHistoryReport(source_database=str(path), dry_run=True)
    if not path.exists():
        return report

    with _connect(path) as conn:
        interaction_columns = _table_columns(conn, "telegram_interactions")
        route_columns = _table_columns(conn, "route_executions")
        handler_columns = _table_columns(conn, "handler_executions")
        report.detected = _INTERACTION_COLUMNS <= interaction_columns
        if report.detected:
            report.total_interactions = _table_count(conn, "telegram_interactions")
        if _ROUTE_COLUMNS <= route_columns:
            report.total_routes = _table_count(conn, "route_executions")
        if _HANDLER_COLUMNS <= handler_columns:
            report.total_handlers = _table_count(conn, "handler_executions")

    tracked_interactions = _tracked_count(target_db, "telegram_interactions") if target_db else 0
    tracked_routes = _tracked_count(target_db, "route_executions") if target_db else 0
    tracked_handlers = _tracked_count(target_db, "handler_executions") if target_db else 0
    report.pending_interactions = max(0, report.total_interactions - tracked_interactions)
    report.pending_routes = max(0, report.total_routes - tracked_routes)
    report.pending_handlers = max(0, report.total_handlers - tracked_handlers)
    report.skipped_tracked = tracked_interactions + tracked_routes + tracked_handlers
    return report


def _json_value(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, (dict, list, str, int, float, bool)):
        if isinstance(value, str):
            try:
                return json.loads(value)
            except json.JSONDecodeError:
                return value
        return value
    return str(value)


def _json_text(value: Any, *, default: Any) -> str:
    parsed = _json_value(value)
    if parsed is None:
        parsed = default
    if isinstance(parsed, str):
        return parsed
    return json.dumps(parsed)


def _track(
    db: Database, source_kind: str, source_id: int, target_kind: str, target_id: int | None
) -> None:
    db.execute(
        """
        INSERT OR REPLACE INTO tg_legacy_imports
          (source_kind, source_id, target_kind, target_id, imported_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (source_kind, source_id, target_kind, target_id, db.now()),
    )


def _tracked_target(db: Database, source_kind: str, source_id: int) -> int | None:
    row = db.query_one(
        "SELECT target_id FROM tg_legacy_imports WHERE source_kind = ? AND source_id = ?",
        (source_kind, source_id),
    )
    if row is None or row["target_id"] is None:
        return None
    return int(row["target_id"])


def _event_kind(update: dict[str, Any]) -> str:
    mapping = {
        "message": "telegram.message.new",
        "edited_message": "telegram.message.edited",
        "channel_post": "telegram.channel_post.new",
        "edited_channel_post": "telegram.channel_post.edited",
        "business_message": "telegram.business_message.new",
        "edited_business_message": "telegram.business_message.edited",
        "callback_query": "telegram.callback_query.new",
        "message_reaction": "telegram.message.reaction",
        "message_reaction_count": "telegram.message.reaction_count",
    }
    for key, kind in mapping.items():
        if key in update:
            return kind
    return "telegram.update.legacy"


def _target_subject_ref(
    db: Database, update_row_id: int | None, update_id: int | None
) -> str | None:
    if update_row_id is not None:
        row = db.query_one(
            "SELECT ref FROM tg_messages WHERE update_row_id = ? ORDER BY id ASC LIMIT 1",
            (update_row_id,),
        )
        if row is not None:
            return str(row["ref"])
    return f"update:{update_id}" if update_id is not None else None


def migrate_tgex_history(
    source_database: str | Path,
    target_db: Database,
    *,
    bot_ref: str = "bot:main",
    dry_run: bool = False,
    limit: int | None = None,
) -> TgexHistoryReport:
    report = inspect_tgex_history(source_database, target_db=target_db)
    report.dry_run = dry_run
    if not report.detected or dry_run:
        return report
    report.skipped_tracked = 0

    target_db.init_schema()
    bot_id = target_db.ensure_bot(bot_ref)
    source_path = _source_path(source_database)
    pending_limit = max(0, limit) if limit is not None else None

    with _connect(source_path) as source:
        interaction_rows = source.execute(
            "SELECT * FROM telegram_interactions ORDER BY id ASC"
        ).fetchall()
        considered = 0
        for row in interaction_rows:
            source_id = int(row["id"])
            if _tracked_target(target_db, "telegram_interactions", source_id) is not None:
                report.skipped_tracked += 1
                continue
            if pending_limit is not None and considered >= pending_limit:
                break
            considered += 1
            raw_update = _json_value(row["raw_update"])
            if not isinstance(raw_update, dict):
                report.invalid_interactions += 1
                continue
            update_id = row["update_id"]
            existing = target_db.query_one(
                "SELECT id FROM tg_updates WHERE bot_id = ? AND update_id = ?",
                (bot_id, update_id),
            )
            if existing is None:
                ingest_update(
                    target_db,
                    bot_ref,
                    str(row["source"] or "tgex-import"),
                    raw_update,
                    media_policy=MediaPolicy(storage_mode="skip"),
                )
                existing = target_db.query_one(
                    "SELECT id FROM tg_updates WHERE bot_id = ? AND update_id = ?",
                    (bot_id, update_id),
                )
                report.imported_interactions += 1
            else:
                report.linked_existing_interactions += 1
            if existing is None:
                report.invalid_interactions += 1
                continue
            update_row_id = int(existing["id"])
            target_db.execute(
                """
                UPDATE tg_updates
                SET source = ?, status = ?, error = ?, received_at = ?, processed_at = ?
                WHERE id = ?
                """,
                (
                    str(row["source"] or "tgex-import"),
                    str(row["status"] or "normalized"),
                    row["error"],
                    str(row["received_at"]),
                    str(row["processed_at"]) if row["processed_at"] is not None else None,
                    update_row_id,
                ),
            )
            _track(target_db, "telegram_interactions", source_id, "tg_updates", update_row_id)

        if _ROUTE_COLUMNS <= _table_columns(source, "route_executions"):
            route_rows = source.execute("SELECT * FROM route_executions ORDER BY id ASC").fetchall()
            considered = 0
            for row in route_rows:
                source_id = int(row["id"])
                if _tracked_target(target_db, "route_executions", source_id) is not None:
                    report.skipped_tracked += 1
                    continue
                if pending_limit is not None and considered >= pending_limit:
                    break
                considered += 1
                raw_update = _json_value(row["raw_update"])
                if not isinstance(raw_update, dict):
                    raw_update = {}
                route_update_id = int(row["update_id"]) if row["update_id"] is not None else None
                update_row = (
                    target_db.query_one(
                        "SELECT id FROM tg_updates WHERE bot_id = ? AND update_id = ?",
                        (bot_id, route_update_id),
                    )
                    if route_update_id is not None
                    else None
                )
                route_target_update_row_id = (
                    int(update_row["id"]) if update_row is not None else None
                )
                target_id = target_db.execute(
                    """
                    INSERT INTO tg_route_executions
                      (tg_update_row_id, subject_ref, event_kind, matched_routes,
                       overall_status, error, received_at, source, raw_update)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        route_target_update_row_id,
                        _target_subject_ref(
                            target_db,
                            route_target_update_row_id,
                            route_update_id,
                        ),
                        _event_kind(raw_update),
                        _json_text(row["matched_routes"], default=[]),
                        str(row["overall_status"] or "processed"),
                        row["error"],
                        str(row["received_at"]),
                        str(row["source"] or "tgex-import"),
                        json.dumps(raw_update),
                    ),
                )
                _track(target_db, "route_executions", source_id, "tg_route_executions", target_id)
                report.imported_routes += 1

        if _HANDLER_COLUMNS <= _table_columns(source, "handler_executions"):
            handler_rows = source.execute(
                "SELECT * FROM handler_executions ORDER BY id ASC"
            ).fetchall()
            considered = 0
            for row in handler_rows:
                source_id = int(row["id"])
                if _tracked_target(target_db, "handler_executions", source_id) is not None:
                    report.skipped_tracked += 1
                    continue
                if pending_limit is not None and considered >= pending_limit:
                    break
                considered += 1
                target_route_id = _tracked_target(
                    target_db, "route_executions", int(row["route_execution_id"])
                )
                if target_route_id is None:
                    report.skipped_unmapped_handlers += 1
                    continue
                target_id = target_db.execute(
                    """
                    INSERT INTO tg_handler_executions
                      (route_execution_id, route_name, handler_name, ok, result, error,
                       started_at, finished_at, duration_ms)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        target_route_id,
                        str(row["route_name"]),
                        str(row["handler_name"]),
                        1 if bool(row["ok"]) else 0,
                        _json_text(row["result"], default=None)
                        if row["result"] is not None
                        else None,
                        row["error"],
                        str(row["started_at"]),
                        str(row["finished_at"]),
                        row["duration_ms"],
                    ),
                )
                _track(
                    target_db, "handler_executions", source_id, "tg_handler_executions", target_id
                )
                report.imported_handlers += 1

    final = inspect_tgex_history(source_database, target_db=target_db)
    report.pending_interactions = final.pending_interactions
    report.pending_routes = final.pending_routes
    report.pending_handlers = final.pending_handlers
    return report
