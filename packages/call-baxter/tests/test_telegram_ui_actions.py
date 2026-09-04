from __future__ import annotations

from datetime import datetime, timezone
import json

import pytest

from call_baxter.models import ActionInvocation, EventEnvelope
from call_baxter.plugins import telegram
from call_baxter.registry import Registry
from call_baxter.runtime_actions import ActionRunner
from call_baxter.store.db import Database
from call_baxter.testing.fake_telegram import FakeTelegramApi


class FakeEditApi:
    def __init__(self, *, error: Exception | None = None) -> None:
        self.error = error
        self.calls: list[dict[str, object]] = []
        self.closed = False

    def edit_message_text(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        reply_markup: str | None = None,
    ) -> dict[str, object]:
        self.calls.append(
            {
                "chat_id": chat_id,
                "message_id": message_id,
                "text": text,
                "reply_markup": reply_markup,
            }
        )
        if self.error is not None:
            raise self.error
        return {"message_id": message_id, "text": text}

    def close(self) -> None:
        self.closed = True


class FakeAnswerApi:
    def __init__(self, *, error: Exception | None = None) -> None:
        self.error = error
        self.calls: list[dict[str, object]] = []
        self.closed = False

    def answer_callback_query(
        self,
        callback_query_id: str,
        text: str | None = None,
        show_alert: bool = False,
    ) -> dict[str, object]:
        self.calls.append(
            {
                "callback_query_id": callback_query_id,
                "text": text,
                "show_alert": show_alert,
            }
        )
        if self.error is not None:
            raise self.error
        return self.calls[-1]

    def close(self) -> None:
        self.closed = True


def test_edit_message_action_calls_telegram_api(monkeypatch) -> None:
    api = FakeEditApi()
    monkeypatch.setattr(telegram, "_build_api", lambda _config: api)
    executor = telegram._make_edit_message_executor({})
    result = executor(
        ActionInvocation(
            kind="telegram.edit_message_text",
            args={
                "chat_id": 123,
                "message_id": 77,
                "text": "Dashboard",
                "reply_markup": '{"inline_keyboard":[]}',
            },
        ),
        object(),
    )

    assert result.ok is True
    assert result.code == "telegram.edit_message_text"
    assert api.calls == [
        {
            "chat_id": 123,
            "message_id": 77,
            "text": "Dashboard",
            "reply_markup": '{"inline_keyboard":[]}',
        }
    ]
    assert api.closed is True


def test_edit_message_action_accepts_already_rendered_state(monkeypatch) -> None:
    api = FakeEditApi(error=RuntimeError("Bad Request: message is not modified"))
    monkeypatch.setattr(telegram, "_build_api", lambda _config: api)
    executor = telegram._make_edit_message_executor({})
    result = executor(
        ActionInvocation(
            kind="telegram.edit_message_text",
            args={"chat_id": 123, "message_id": 77, "text": "Dashboard"},
        ),
        object(),
    )

    assert result.ok is True
    assert result.code == "telegram.edit_message_text.unchanged"
    assert result.outputs == {"unchanged": True}
    assert api.closed is True


def test_edit_message_definition_is_bounded_to_message_edit_fields() -> None:
    definition = telegram._edit_message_definition()
    assert definition.kind == "telegram.edit_message_text"
    assert {field.name for field in definition.expects.required} == {
        "chat_id",
        "message_id",
        "text",
    }
    assert {field.name for field in definition.expects.optional} == {"reply_markup"}


@pytest.mark.parametrize(
    "message",
    [
        "Bad Request: query is too old and response timeout expired or query ID is invalid",
        "Bad Request: query ID is invalid",
        "QUERY_ID_INVALID",
    ],
)
def test_answer_callback_action_treats_expired_or_unknown_ids_as_stale(
    monkeypatch, message: str
) -> None:
    api = FakeAnswerApi(error=RuntimeError(message))
    monkeypatch.setattr(telegram, "_build_api", lambda _config: api)
    executor = telegram._make_answer_callback_executor({})

    result = executor(
        ActionInvocation(
            kind="telegram.answer_callback_query",
            args={"callback_query_id": "cbq-expired", "text": "Done"},
        ),
        object(),
    )

    assert result.ok is True
    assert result.code == "telegram.answer_callback_query.stale"
    assert result.outputs == {
        "ignored": True,
        "reason": "stale_or_unknown_callback",
    }
    assert api.closed is True


def test_answer_callback_action_does_not_hide_unrelated_api_failures(monkeypatch) -> None:
    api = FakeAnswerApi(error=RuntimeError("Bad Gateway"))
    monkeypatch.setattr(telegram, "_build_api", lambda _config: api)
    executor = telegram._make_answer_callback_executor({})

    with pytest.raises(RuntimeError, match="Bad Gateway"):
        executor(
            ActionInvocation(
                kind="telegram.answer_callback_query",
                args={"callback_query_id": "cbq-1"},
            ),
            object(),
        )

    assert api.closed is True


def test_fake_telegram_records_ui_action_scenarios() -> None:
    api = FakeTelegramApi()
    markup = '{"inline_keyboard":[[{"text":"Status","callback_data":"status"}]]}'

    sent = api.send_message(123, "Choose", reply_markup=markup)
    edited = api.edit_message_text(123, 999, "Status", reply_markup=markup)
    answered = api.answer_callback_query("cbq-1", text="Done", show_alert=True)

    assert api.sent_messages == [
        {
            "chat_id": 123,
            "text": "Choose",
            "reply_to_message_id": None,
            "reply_markup": markup,
        }
    ]
    assert api.edited_messages == [
        {
            "chat_id": 123,
            "message_id": 999,
            "text": "Status",
            "reply_markup": markup,
        }
    ]
    assert api.answered_callbacks == [
        {
            "callback_query_id": "cbq-1",
            "text": "Done",
            "show_alert": True,
        }
    ]
    assert sent["reply_markup"] == markup
    assert edited["reply_markup"] == markup
    assert answered["callback_query_id"] == "cbq-1"


def test_extended_message_mutation_actions_call_telegram_api(monkeypatch) -> None:
    api = FakeTelegramApi()
    monkeypatch.setattr(telegram, "_build_api", lambda _config: api)

    photo = telegram._make_send_photo_executor({})(
        ActionInvocation(
            kind="telegram.send_photo",
            args={
                "chat_id": 123,
                "filename": "status.jpg",
                "data": "\x00\xffphoto",
                "caption": "status",
            },
        ),
        object(),
    )
    document = telegram._make_send_document_executor({})(
        ActionInvocation(
            kind="telegram.send_document",
            args={
                "chat_id": 123,
                "filename": "report.bin",
                "data": "\x01\xfe-document",
            },
        ),
        object(),
    )
    reaction = telegram._make_set_message_reaction_executor({})(
        ActionInvocation(
            kind="telegram.set_message_reaction",
            args={"chat_id": 123, "message_id": 77, "emoji": "👍", "is_big": True},
        ),
        object(),
    )
    deleted = telegram._make_delete_message_executor({})(
        ActionInvocation(
            kind="telegram.delete_message",
            args={"chat_id": 123, "message_id": 78},
        ),
        object(),
    )
    pinned = telegram._make_pin_chat_message_executor({})(
        ActionInvocation(
            kind="telegram.pin_chat_message",
            args={"chat_id": 123, "message_id": 79, "disable_notification": True},
        ),
        object(),
    )
    unpinned = telegram._make_unpin_chat_message_executor({})(
        ActionInvocation(
            kind="telegram.unpin_chat_message",
            args={"chat_id": 123, "message_id": 79},
        ),
        object(),
    )

    assert photo.code == "telegram.send_photo"
    assert document.code == "telegram.send_document"
    assert reaction.code == "telegram.set_message_reaction"
    assert deleted.code == "telegram.delete_message"
    assert pinned.code == "telegram.pin_chat_message"
    assert unpinned.code == "telegram.unpin_chat_message"
    assert api.sent_photos[0]["photo"] == b"\x00\xffphoto"
    assert api.sent_documents[0]["document"] == b"\x01\xfe-document"
    assert api.reactions == [
        {"chat_id": 123, "message_id": 77, "emoji": "👍", "is_big": True}
    ]
    assert api.deleted_messages == [{"chat_id": 123, "message_id": 78}]
    assert api.pinned_messages == [
        {"chat_id": 123, "message_id": 79, "disable_notification": True}
    ]
    assert api.unpinned_messages == [{"chat_id": 123, "message_id": 79}]


def test_structured_interaction_actions_are_registered_for_rule_use() -> None:
    registry = Registry()
    telegram.register(registry, {"api_factory": "call_baxter.testing.fake_telegram:FakeTelegramApi"})

    assert {
        "telegram.answer_callback_query",
        "telegram.delete_message",
        "telegram.edit_message_text",
        "telegram.pin_chat_message",
        "telegram.request_decision",
        "telegram.request_confirmation",
        "telegram.send_document",
        "telegram.send_message",
        "telegram.send_photo",
        "telegram.send_progress",
        "telegram.set_message_reaction",
        "telegram.unpin_chat_message",
        "telegram.update_progress",
    } <= set(registry.action_definitions)
    decision = registry.action_definitions["telegram.request_decision"]
    assert {field.name for field in decision.expects.required} == {
        "chat_id",
        "text",
        "correlation_id",
        "source",
        "options",
    }


def test_decision_request_executor_builds_markup_and_returns_audit_metadata(monkeypatch) -> None:
    api = FakeTelegramApi()
    monkeypatch.setattr(telegram, "_build_api", lambda _config: api)
    result = telegram._make_decision_request_executor({})(
        ActionInvocation(
            kind="telegram.request_decision",
            args={
                "chat_id": 123,
                "text": "Choose",
                "correlation_id": "decision-7",
                "source": "agent.ops",
                "options": [
                    {"label": "Proceed", "action": "proceed"},
                    {"label": "Stop", "action": "stop"},
                ],
                "timeout_seconds": 60,
                "default_action": "stop",
            },
        ),
        object(),
    )

    assert result.code == "telegram.request_decision"
    assert result.outputs["interaction"] == {
        "kind": "decision",
        "correlation_id": "decision-7",
        "source": "agent.ops",
        "timeout_seconds": 60,
        "default_action": "stop",
        "actions": ["proceed", "stop"],
    }
    markup = json.loads(str(api.sent_messages[0]["reply_markup"]))
    assert markup["inline_keyboard"][0][0]["callback_data"] == (
        "cbx1|d|decision-7|proceed|agent.ops"
    )


def test_progress_actions_send_then_edit_compact_tracker(monkeypatch) -> None:
    api = FakeTelegramApi()
    monkeypatch.setattr(telegram, "_build_api", lambda _config: api)
    send_result = telegram._make_send_progress_executor({})(
        ActionInvocation(
            kind="telegram.send_progress",
            args={
                "chat_id": 123,
                "title": "Release",
                "phases": ["Build", "Test", "Publish"],
                "current_phase": 1,
                "status": "running",
            },
        ),
        object(),
    )
    update_result = telegram._make_update_progress_executor({})(
        ActionInvocation(
            kind="telegram.update_progress",
            args={
                "chat_id": 123,
                "message_id": 999,
                "title": "Release",
                "phases": ["Build", "Test", "Publish"],
                "current_phase": 2,
                "status": "running",
                "detail": "focused tests green",
            },
        ),
        object(),
    )

    assert send_result.code == "telegram.send_progress"
    assert api.sent_messages[0]["text"] == (
        "Release [1/3] running\n▶ Build · ○ Test · ○ Publish"
    )
    assert update_result.code == "telegram.update_progress"
    assert api.edited_messages[0]["text"] == (
        "Release [2/3] running\n✓ Build · ▶ Test · ○ Publish\nfocused tests green"
    )


def test_structured_callback_is_enriched_for_rule_matching_and_replay() -> None:
    event = EventEnvelope(
        source="telegram",
        kind="telegram.callback_query.new",
        subject_ref="tg-callback:cbq-1",
        occurred_at=datetime(2026, 8, 22, tzinfo=timezone.utc),
        attrs={
            "callback_query_id": "cbq-1",
            "callback_ref": "tg-callback:cbq-1",
            "data": "cbx1|c|release-074|approve|agent.release",
            "raw_update": {},
        },
    )

    enriched = telegram._enrich_structured_callback(event)

    assert enriched.attrs["interaction_kind"] == "confirmation"
    assert enriched.attrs["correlation_id"] == "release-074"
    assert enriched.attrs["interaction_action"] == "approve"
    assert enriched.attrs["interaction_source"] == "agent.release"


def test_unstructured_callback_remains_backward_compatible() -> None:
    event = EventEnvelope(
        source="telegram",
        kind="telegram.callback_query.new",
        occurred_at=datetime(2026, 8, 22, tzinfo=timezone.utc),
        attrs={"data": "legacy-action"},
    )

    assert telegram._enrich_structured_callback(event) == event


def test_send_message_inline_keyboard_runs_through_runtime_contract(tmp_path) -> None:
    registry = Registry()
    telegram.register(registry, {"api_factory": "call_baxter.testing.fake_telegram:FakeTelegramApi"})
    db = Database(tmp_path / "state.db")
    db.init_schema()
    runner = ActionRunner(db=db, runtime_context=object())
    event = EventEnvelope(
        source="agent",
        kind="telegram.message.new",
        subject_ref="tg-message:send-1",
        occurred_at=datetime(2026, 8, 22, tzinfo=timezone.utc),
        attrs={"chat_id": 321},
    )
    reply_markup = (
        '{"inline_keyboard":[[{"text":"Status","callback_data":"status"}]]}'
    )
    action = ActionInvocation(
        kind="telegram.send_message",
        args={
            "chat_id": "{{ event.attrs.chat_id }}",
            "text": "Choose",
            "reply_markup": reply_markup,
        },
    )

    refs, ok = runner.run_chain(action, event, registry)

    assert ok is True
    assert len(refs) == 1
    stored = db.list_actions(kind="telegram.send_message")
    assert stored[0]["args"]["chat_id"] == 321
    assert stored[0]["args"]["reply_markup"] == reply_markup
    assert stored[0]["status"] == "ok"
    assert stored[0]["result"]["outputs"]["payload"]["reply_markup"] == reply_markup


def test_structured_action_runs_through_template_and_runtime_contract(tmp_path) -> None:
    registry = Registry()
    telegram.register(registry, {"api_factory": "call_baxter.testing.fake_telegram:FakeTelegramApi"})
    db = Database(tmp_path / "state.db")
    db.init_schema()
    runner = ActionRunner(db=db, runtime_context=object())
    event = EventEnvelope(
        source="agent",
        kind="telegram.message.new",
        subject_ref="tg-message:1",
        occurred_at=datetime(2026, 8, 22, tzinfo=timezone.utc),
        attrs={"chat_id": 321, "correlation_id": "deploy-9"},
    )
    action = ActionInvocation(
        kind="telegram.request_confirmation",
        args={
            "chat_id": "{{ event.attrs.chat_id }}",
            "text": "Deploy now?",
            "correlation_id": "{{ event.attrs.correlation_id }}",
            "source": "agent.deploy",
            "default_action": "reject",
        },
    )

    refs, ok = runner.run_chain(action, event, registry)

    assert ok is True
    assert len(refs) == 1
    stored = db.list_actions(kind="telegram.request_confirmation")
    assert stored[0]["args"]["chat_id"] == 321
    assert stored[0]["args"]["correlation_id"] == "deploy-9"
    assert stored[0]["status"] == "ok"
    assert stored[0]["result"]["outputs"]["interaction"]["source"] == "agent.deploy"
