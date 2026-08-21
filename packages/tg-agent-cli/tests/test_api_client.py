from __future__ import annotations

import json
from unittest.mock import Mock

import httpx
import pytest

from tg_agent_cli.api.client import TelegramBotApi


def test_telegram_bot_api_close_closes_owned_http_client() -> None:
    client = Mock()
    api = TelegramBotApi("123:test-token", client=client)

    api.close()

    client.close.assert_called_once_with()


@pytest.mark.parametrize(
    'reply_markup',
    [
        {'inline_keyboard': [[{'text': 'Status', 'callback_data': 'cmd:status'}]]},
        '{"inline_keyboard":[[{"text":"Status","callback_data":"cmd:status"}]]}',
    ],
)
def test_send_message_sends_reply_markup_as_json_object(reply_markup: object) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={'ok': True, 'result': {'message_id': 1, 'chat': {'id': 123}}},
        )

    with TelegramBotApi(
        '123:test-token',
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    ) as api:
        api.send_message(123, 'Choose', reply_markup=reply_markup)  # type: ignore[arg-type]

    payload = json.loads(requests[0].content)
    assert payload['reply_markup'] == {
        'inline_keyboard': [[{'text': 'Status', 'callback_data': 'cmd:status'}]]
    }


@pytest.mark.parametrize('reply_markup', ['not-json', '[]'])
def test_send_message_rejects_invalid_reply_markup_json(reply_markup: str) -> None:
    api = TelegramBotApi('123:test-token', client=Mock())
    try:
        with pytest.raises(ValueError, match='reply_markup'):
            api.send_message(123, 'Choose', reply_markup=reply_markup)
    finally:
        api.close()


@pytest.mark.parametrize('text', ['', 'x' * 4097])
def test_send_message_rejects_text_outside_telegram_limits(text: str) -> None:
    client = Mock()
    api = TelegramBotApi('123:test-token', client=client)
    try:
        with pytest.raises(ValueError, match='sendMessage text'):
            api.send_message(123, text)
        client.post.assert_not_called()
    finally:
        api.close()


def test_answer_callback_query_accepts_boolean_result_and_telegram_text_limit() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={'ok': True, 'result': True})

    with TelegramBotApi(
        '123:test-token',
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    ) as api:
        assert api.answer_callback_query('callback-1', text='x' * 200) == {'result': True}

    assert json.loads(requests[0].content)['text'] == 'x' * 200


def test_answer_callback_query_rejects_text_over_telegram_limit() -> None:
    client = Mock()
    api = TelegramBotApi('123:test-token', client=client)
    try:
        with pytest.raises(ValueError, match='answerCallbackQuery text'):
            api.answer_callback_query('callback-1', text='x' * 201)
        client.post.assert_not_called()
    finally:
        api.close()


def test_edit_message_text_preserves_markup_when_reply_markup_is_omitted() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={"ok": True, "result": {"message_id": 7, "chat": {"id": 123}}},
        )

    with TelegramBotApi(
        "123:test-token",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    ) as api:
        api.edit_message_text(123, 7, "Updated")

    payload = json.loads(requests[0].content)
    assert payload == {"chat_id": 123, "message_id": 7, "text": "Updated"}


def test_edit_message_text_sends_inline_keyboard_as_json_object() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={"ok": True, "result": {"message_id": 7, "chat": {"id": 123}}},
        )

    with TelegramBotApi(
        "123:test-token",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    ) as api:
        api.edit_message_text(
            123,
            7,
            "Updated",
            reply_markup='{"inline_keyboard":[[{"text":"Back","callback_data":"back"}]]}',
        )

    payload = json.loads(requests[0].content)
    assert payload["reply_markup"] == {
        "inline_keyboard": [[{"text": "Back", "callback_data": "back"}]]
    }


def test_get_updates_extends_http_timeout_beyond_long_poll_timeout() -> None:
    request_timeouts: list[dict[str, float]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        request_timeouts.append(request.extensions["timeout"])
        return httpx.Response(200, json={"ok": True, "result": []})

    with TelegramBotApi(
        "123:test-token",
        client=httpx.Client(transport=httpx.MockTransport(handler), timeout=20.0),
    ) as api:
        assert api.get_updates(timeout=30) == []

    assert request_timeouts[0]["read"] == 35.0


def test_set_webhook_sends_optional_secret_token() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"ok": True, "result": {"configured": True}})

    with TelegramBotApi(
        "123:test-token",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    ) as api:
        result = api.set_webhook(
            "https://example.test/webhook",
            allowed_updates=["message"],
            secret_token="header-secret",
        )

    assert result == {"configured": True}
    assert requests[0].read().decode("utf-8") == (
        '{"url":"https://example.test/webhook",'
        '"allowed_updates":["message"],"secret_token":"header-secret"}'
    )


def test_telegram_bot_api_context_manager_closes_http_client() -> None:
    client = Mock()

    with TelegramBotApi("123:test-token", client=client) as api:
        assert api.base_url.endswith("/bot123:test-token")

    client.close.assert_called_once_with()
