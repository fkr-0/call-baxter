from __future__ import annotations

from datetime import datetime
from math import ceil
from statistics import mean, median
from typing import Any

from ..store.db import Database
from .parsing import parse_dt, validate_limit


def _seconds_between(start: str, end: str) -> float | None:
    started = parse_dt(start)
    finished = parse_dt(end)
    if started is None or finished is None:
        return None
    return max(0.0, (finished - started).total_seconds())


def _percentile(values: list[float], percentile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = max(0, ceil(percentile * len(ordered)) - 1)
    return ordered[index]


class OperatorQueryService:
    """Read-only operator analytics and audit helpers over the projection DB."""

    def __init__(self, db: Database):
        self.db = db

    def chat_stats(self, chat_ref: str) -> dict[str, Any]:
        chat = self.db.query_one(
            """
            SELECT ref, chat_id, type, title, username, first_name,
                   first_seen_at, last_seen_at
            FROM tg_chats
            WHERE ref = ?
            """,
            (chat_ref,),
        )
        if chat is None:
            raise KeyError(chat_ref)

        messages = self.db.query_all(
            """
            SELECT ref, date_ts, is_outbound, media_kind
            FROM tg_messages
            WHERE chat_id = ?
            ORDER BY date_ts ASC, message_id ASC
            """,
            (chat["chat_id"],),
        )
        callback_row = self.db.query_one(
            """
            SELECT COUNT(*) AS total,
                   COALESCE(SUM(CASE WHEN q.answered = 1 THEN 1 ELSE 0 END), 0) AS answered
            FROM tg_callback_queries q
            JOIN tg_messages m ON m.ref = q.message_ref
            WHERE m.chat_id = ?
            """,
            (chat["chat_id"],),
        )

        inbound = 0
        outbound = 0
        media = 0
        active_hours: dict[str, int] = {}
        response_times: list[float] = []
        pending_inbound_at: str | None = None
        first_message_at: datetime | None = None
        last_message_at: datetime | None = None

        for row in messages:
            timestamp = parse_dt(row["date_ts"])
            if timestamp is not None:
                if first_message_at is None:
                    first_message_at = timestamp
                last_message_at = timestamp
                hour = f"{timestamp.hour:02d}"
                active_hours[hour] = active_hours.get(hour, 0) + 1

            if row["media_kind"] not in (None, "text"):
                media += 1

            if bool(row["is_outbound"]):
                outbound += 1
                if pending_inbound_at is not None and row["date_ts"] is not None:
                    elapsed = _seconds_between(pending_inbound_at, row["date_ts"])
                    if elapsed is not None:
                        response_times.append(elapsed)
                    pending_inbound_at = None
            else:
                inbound += 1
                if row["date_ts"] is not None:
                    # Treat consecutive inbound messages as one operator turn and
                    # measure from the most recent prompt to the first bot reply.
                    pending_inbound_at = str(row["date_ts"])

        total_callbacks = int(callback_row["total"]) if callback_row is not None else 0
        answered_callbacks = int(callback_row["answered"]) if callback_row is not None else 0
        p95 = _percentile(response_times, 0.95)
        return {
            "chat": {
                "ref": chat["ref"],
                "chat_id": chat["chat_id"],
                "type": chat["type"],
                "title": chat["title"],
                "username": chat["username"],
                "first_name": chat["first_name"],
            },
            "messages": {
                "total": len(messages),
                "inbound": inbound,
                "outbound": outbound,
                "media": media,
                "first_at": first_message_at,
                "last_at": last_message_at,
            },
            "callbacks": {
                "total": total_callbacks,
                "answered": answered_callbacks,
                "unanswered": total_callbacks - answered_callbacks,
            },
            "response_time_seconds": {
                "samples": len(response_times),
                "average": round(mean(response_times), 3) if response_times else None,
                "median": round(median(response_times), 3) if response_times else None,
                "p95": round(p95, 3) if p95 is not None else None,
            },
            "active_hours_utc": dict(sorted(active_hours.items())),
        }

    def callback_audit(self, callback_ref: str) -> dict[str, Any]:
        row = self.db.query_one(
            """
            SELECT q.ref, q.callback_query_id, q.data, q.answered, q.answered_at,
                   q.received_at, q.message_ref, u.ref AS from_user_ref,
                   u.username AS from_username, u.first_name AS from_first_name,
                   m.message_id, m.date_ts AS message_date_ts,
                   COALESCE(m.text, m.caption) AS message_text,
                   c.ref AS chat_ref, c.title AS chat_title, c.username AS chat_username
            FROM tg_callback_queries q
            LEFT JOIN tg_users u ON u.user_id = q.from_user_id
            LEFT JOIN tg_messages m ON m.ref = q.message_ref
            LEFT JOIN tg_chats c ON c.chat_id = m.chat_id
            WHERE q.ref = ?
            """,
            (callback_ref,),
        )
        if row is None:
            raise KeyError(callback_ref)

        actions = self.db.query_all(
            """
            SELECT ref, action_kind, ok, created_at, finished_at, error
            FROM tg_actions
            WHERE subject_ref = ?
            ORDER BY created_at ASC, id ASC
            """,
            (callback_ref,),
        )
        return {
            "callback": {
                "ref": row["ref"],
                "callback_query_id": row["callback_query_id"],
                "data": row["data"],
                "answered": bool(row["answered"]),
                "received_at": parse_dt(row["received_at"]),
                "answered_at": parse_dt(row["answered_at"]),
                "response_delay_seconds": (
                    _seconds_between(row["received_at"], row["answered_at"])
                    if row["answered_at"] is not None
                    else None
                ),
            },
            "actor": {
                "ref": row["from_user_ref"],
                "username": row["from_username"],
                "first_name": row["from_first_name"],
            },
            "source_message": {
                "ref": row["message_ref"],
                "message_id": row["message_id"],
                "date": parse_dt(row["message_date_ts"]),
                "text": row["message_text"],
                "chat_ref": row["chat_ref"],
                "chat_title": row["chat_title"],
                "chat_username": row["chat_username"],
            },
            "actions": [
                {
                    "ref": action["ref"],
                    "kind": action["action_kind"],
                    "ok": None if action["ok"] is None else bool(action["ok"]),
                    "created_at": parse_dt(action["created_at"]),
                    "finished_at": parse_dt(action["finished_at"]),
                    "error": action["error"],
                }
                for action in actions
            ],
        }

    def export_markdown(
        self,
        chat_ref: str,
        *,
        thread_id: int | None = None,
        limit: int = 1000,
    ) -> str:
        validate_limit(limit)
        chat = self.db.query_one(
            """
            SELECT ref, chat_id, type, title, username, first_name
            FROM tg_chats
            WHERE ref = ?
            """,
            (chat_ref,),
        )
        if chat is None:
            raise KeyError(chat_ref)

        sql = """
            SELECT m.ref, m.message_id, m.date_ts, m.text, m.caption, m.media_kind,
                   m.reply_to_ref, m.thread_id, m.is_outbound,
                   u.ref AS user_ref, u.username, u.first_name
            FROM tg_messages m
            LEFT JOIN tg_users u ON u.user_id = m.from_user_id
            WHERE m.chat_id = ?
        """
        params: list[object] = [chat["chat_id"]]
        if thread_id is not None:
            sql += " AND m.thread_id = ?"
            params.append(thread_id)
        sql += " ORDER BY m.date_ts DESC, m.message_id DESC LIMIT ?"
        params.append(limit)
        rows = list(reversed(self.db.query_all(sql, tuple(params))))

        display_name = (
            chat["title"]
            or (f"@{chat['username']}" if chat["username"] else None)
            or chat["first_name"]
            or chat["ref"]
        )
        lines = [f"# Telegram export: {display_name}", "", f"- Chat: `{chat['ref']}`"]
        if thread_id is not None:
            lines.append(f"- Thread: `{thread_id}`")
        lines.extend([f"- Messages: {len(rows)}", ""])

        for row in rows:
            timestamp = parse_dt(row["date_ts"])
            timestamp_text = timestamp.isoformat() if timestamp is not None else "unknown-time"
            if bool(row["is_outbound"]):
                author = "Bot"
            elif row["username"]:
                author = f"@{row['username']}"
            else:
                author = row["first_name"] or row["user_ref"] or "Unknown"

            lines.append(f"## {timestamp_text} — {author}")
            lines.append("")
            lines.append(f"Reference: `{row['ref']}`")
            if row["reply_to_ref"]:
                lines.append(f"Reply to: `{row['reply_to_ref']}`")
            if row["thread_id"] is not None:
                lines.append(f"Thread: `{row['thread_id']}`")
            lines.append("")

            body = row["text"] or row["caption"] or ""
            if body:
                lines.append(str(body))
                lines.append("")
            if row["media_kind"] not in (None, "text"):
                lines.append(f"_Media: {row['media_kind']}_")
                lines.append("")

        return "\n".join(lines).rstrip() + "\n"
