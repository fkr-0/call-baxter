from __future__ import annotations

from tg_agent_cli.services.actions import ActionQueryService, ActionService
from tg_agent_cli.services.status import StatusService


def test_status_service_offline_reports_idle_counts(tg_db) -> None:
    status = StatusService(tg_db).get_status(live=False)

    assert status.mode == "idle"
    assert status.me is None
    assert status.webhook is None
    assert status.db_stats["messages"] == 0
    assert status.db_stats["actions"] == 0


def test_status_service_live_records_webhook_snapshot(tg_db, fake_telegram_api) -> None:
    fake_telegram_api.webhook_info = {
        "url": "https://example.invalid/hook",
        "has_custom_certificate": False,
        "pending_update_count": 2,
        "last_error_date": 1710000000,
        "last_error_message": "temporary",
        "max_connections": 40,
        "ip_address": "127.0.0.1",
        "allowed_updates": ["message"],
    }

    status = StatusService(tg_db, fake_telegram_api).get_status(live=True)

    assert status.mode == "webhook"
    assert status.me is not None
    assert status.me.username == "test_bot"
    assert status.webhook is not None
    assert status.webhook.pending_update_count == 2
    assert tg_db.table_count("tg_webhook_snapshots") == 1


def test_action_service_records_successful_send_text(tg_db, fake_telegram_api) -> None:
    result = ActionService(tg_db, fake_telegram_api).send_text("chat:123", "hello")

    assert result.ok is True
    assert result.action_kind == "send_text"
    assert result.subject_ref == "chat:123"
    assert result.response == {"message_id": 55}
    detail = ActionQueryService(tg_db).get_action(result.ref)
    assert detail.ok is True
    assert detail.request == {"chat_ref": "chat:123", "text": "hello"}
    assert detail.response == {"message_id": 55}
    assert fake_telegram_api.calls == [("send_message", {"chat_id": 123, "text": "hello"})]


def test_action_service_records_failed_send_text(tg_db, fake_telegram_api) -> None:
    fake_telegram_api.raise_on_send_message = RuntimeError("telegram unavailable")

    result = ActionService(tg_db, fake_telegram_api).send_text("chat:456", "hello")

    assert result.ok is False
    assert result.error == "telegram unavailable"
    detail = ActionQueryService(tg_db).get_action(result.ref)
    assert detail.ok is False
    assert detail.error == "telegram unavailable"
