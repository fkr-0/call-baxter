from __future__ import annotations

import pytest

from call_baxter.models import ActionInvocation
from call_baxter.plugins import telegram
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
