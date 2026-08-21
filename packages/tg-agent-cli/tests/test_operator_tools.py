from pathlib import Path

from tg_agent_cli.cli.app import run_cli
from tg_agent_cli.ingest.normalize import ingest_update
from tg_agent_cli.services.operator_tools import OperatorQueryService
from tg_agent_cli.store.db import Database


def _ingest_message(
    db: Database,
    *,
    update_id: int,
    message_id: int,
    date: int,
    text: str,
    user_id: int,
    is_bot: bool,
    reply_to_message_id: int | None = None,
    thread_id: int | None = None,
) -> None:
    message: dict[str, object] = {
        "message_id": message_id,
        "date": date,
        "text": text,
        "chat": {"id": 123, "type": "private", "first_name": "Operator"},
        "from": {
            "id": user_id,
            "is_bot": is_bot,
            "first_name": "Baxter" if is_bot else "Alice",
            "username": "baxterbot" if is_bot else "alice",
        },
    }
    if reply_to_message_id is not None:
        message["reply_to_message"] = {
            "message_id": reply_to_message_id,
            "date": date - 30,
            "chat": {"id": 123, "type": "private"},
        }
    if thread_id is not None:
        message["message_thread_id"] = thread_id
    ingest_update(
        db,
        bot_ref="bot:main",
        source="inject",
        update={"update_id": update_id, "message": message},
    )


def test_chat_stats_reports_turn_response_times_and_active_hours(tmp_path: Path) -> None:
    db = Database(tmp_path / "state.db")
    db.init_schema()
    _ingest_message(db, update_id=1, message_id=1, date=1710000000, text="status?", user_id=42, is_bot=False)
    _ingest_message(db, update_id=2, message_id=2, date=1710000030, text="green", user_id=7, is_bot=True, reply_to_message_id=1)
    _ingest_message(db, update_id=3, message_id=3, date=1710000060, text="details?", user_id=42, is_bot=False)
    _ingest_message(db, update_id=4, message_id=4, date=1710000105, text="all checks pass", user_id=7, is_bot=True, reply_to_message_id=3)

    stats = OperatorQueryService(db).chat_stats("chat:123")

    assert stats["messages"]["total"] == 4
    assert stats["messages"]["inbound"] == 2
    assert stats["messages"]["outbound"] == 2
    assert stats["response_time_seconds"] == {
        "samples": 2,
        "average": 37.5,
        "median": 37.5,
        "p95": 45.0,
    }
    assert sum(stats["active_hours_utc"].values()) == 4

    cli_output = run_cli(
        ["--database-url", str(tmp_path / "state.db"), "chat", "stats", "chat:123"]
    )
    assert "37.5" in cli_output
    assert "inbound" in cli_output


def test_callback_audit_traces_source_message_actor_and_actions(tmp_path: Path) -> None:
    db = Database(tmp_path / "state.db")
    db.init_schema()
    ingest_update(
        db,
        bot_ref="bot:main",
        source="inject",
        update={
            "update_id": 10,
            "callback_query": {
                "id": "cb-approve",
                "chat_instance": "ci-1",
                "data": "approve",
                "from": {
                    "id": 42,
                    "is_bot": False,
                    "first_name": "Alice",
                    "username": "alice",
                },
                "message": {
                    "message_id": 9,
                    "date": 1710000000,
                    "text": "Deploy release?",
                    "chat": {"id": 123, "type": "private", "first_name": "Operator"},
                    "from": {
                        "id": 7,
                        "is_bot": True,
                        "first_name": "Baxter",
                        "username": "baxterbot",
                    },
                },
            },
        },
    )
    bot_id = db.ensure_bot("bot:main")
    action_ref = db.record_action(bot_id, "answer_callback_query", "cbq:cb-approve", {"text": "ok"})
    db.finish_action(action_ref, True, {"ok": True})

    audit = OperatorQueryService(db).callback_audit("cbq:cb-approve")

    assert audit["callback"]["data"] == "approve"
    assert audit["actor"]["username"] == "alice"
    assert audit["source_message"]["ref"] == "msg:123/9"
    assert audit["source_message"]["text"] == "Deploy release?"
    assert audit["actions"][0]["ref"] == action_ref
    assert audit["actions"][0]["ok"] is True

    cli_output = run_cli(
        [
            "--database-url",
            str(tmp_path / "state.db"),
            "callback",
            "audit",
            "cbq:cb-approve",
        ]
    )
    assert "Deploy release?" in cli_output
    assert "alice" in cli_output


def test_export_markdown_orders_messages_and_filters_thread(tmp_path: Path) -> None:
    db = Database(tmp_path / "state.db")
    db.init_schema()
    _ingest_message(db, update_id=1, message_id=1, date=1710000000, text="outside", user_id=42, is_bot=False)
    _ingest_message(db, update_id=2, message_id=2, date=1710000030, text="phase one?", user_id=42, is_bot=False, thread_id=77)
    _ingest_message(db, update_id=3, message_id=3, date=1710000060, text="done", user_id=7, is_bot=True, reply_to_message_id=2, thread_id=77)

    service = OperatorQueryService(db)
    markdown = service.export_markdown("chat:123", thread_id=77)

    assert "# Telegram export: Operator" in markdown
    assert "Thread: `77`" in markdown
    assert "phase one?" in markdown
    assert "done" in markdown
    assert "outside" not in markdown
    assert markdown.index("phase one?") < markdown.index("done")

    output_path = tmp_path / "exports" / "thread.md"
    cli_output = run_cli(
        [
            "--database-url",
            str(tmp_path / "state.db"),
            "export",
            "chat:123",
            "--thread-id",
            "77",
            "--output",
            str(output_path),
        ]
    )
    assert str(output_path) in cli_output
    assert output_path.read_text(encoding="utf-8") == markdown
