from __future__ import annotations

from unittest.mock import Mock

import httpx

from tg_agent_cli.api.client import TelegramBotApi


def test_telegram_bot_api_close_closes_owned_http_client() -> None:
    client = Mock()
    api = TelegramBotApi("123:test-token", client=client)

    api.close()

    client.close.assert_called_once_with()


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
