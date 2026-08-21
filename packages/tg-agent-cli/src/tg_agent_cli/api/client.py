from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx

from ..errors import TelegramApiError

_MAX_MESSAGE_TEXT_CHARS = 4096
_MAX_CALLBACK_ANSWER_TEXT_CHARS = 200


def _validate_text_length(name: str, text: str, *, minimum: int, maximum: int) -> None:
    if not minimum <= len(text) <= maximum:
        raise ValueError(f"{name} must contain {minimum}-{maximum} characters")


def _coerce_reply_markup(reply_markup: dict[str, Any] | str | None) -> dict[str, Any] | None:
    if reply_markup is None:
        return None
    if isinstance(reply_markup, dict):
        return reply_markup
    try:
        parsed = json.loads(reply_markup)
    except json.JSONDecodeError as exc:
        raise ValueError("reply_markup must be valid JSON") from exc
    if not isinstance(parsed, dict):
        raise ValueError("reply_markup JSON must decode to an object")
    return parsed


class TelegramBotApi:
    def __init__(
        self,
        bot_token: str,
        api_base: str = "https://api.telegram.org",
        client: httpx.Client | None = None,
    ):
        self.bot_token = bot_token
        self.api_base = api_base.rstrip("/")
        self._client = client or httpx.Client(timeout=20.0)

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> TelegramBotApi:
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()

    @property
    def base_url(self) -> str:
        return f"{self.api_base}/bot{self.bot_token}"

    @property
    def file_base_url(self) -> str:
        return f"{self.api_base}/file/bot{self.bot_token}"

    def _call(
        self,
        method: str,
        payload: dict[str, Any] | None = None,
        *,
        request_timeout: float | None = None,
    ) -> dict[str, Any] | list[dict[str, Any]]:
        request_kwargs: dict[str, Any] = {"json": payload or {}}
        if request_timeout is not None:
            request_kwargs["timeout"] = request_timeout
        response = self._client.post(f"{self.base_url}/{method}", **request_kwargs)
        response.raise_for_status()
        data = response.json()
        if not data.get("ok", False):
            raise TelegramApiError(data.get("description", "Telegram Bot API returned ok=false"))
        result = data.get("result")
        if isinstance(result, (dict, list)):
            return result
        return {"result": result}

    def _expect_dict(
        self, method: str, result: dict[str, Any] | list[dict[str, Any]]
    ) -> dict[str, Any]:
        if not isinstance(result, dict):
            raise TypeError(f"{method} expected dict result, got {type(result).__name__}")
        return result

    def _expect_list(
        self, method: str, result: dict[str, Any] | list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        if not isinstance(result, list):
            raise TypeError(f"{method} expected list result, got {type(result).__name__}")
        return result

    def get_me(self) -> dict[str, Any]:
        result = self._call("getMe")
        return self._expect_dict("getMe", result)

    def get_webhook_info(self) -> dict[str, Any]:
        result = self._call("getWebhookInfo")
        return self._expect_dict("getWebhookInfo", result)

    def set_webhook(
        self,
        url: str,
        allowed_updates: list[str] | None = None,
        secret_token: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"url": url}
        if allowed_updates is not None:
            payload["allowed_updates"] = allowed_updates
        if secret_token is not None:
            payload["secret_token"] = secret_token
        result = self._call("setWebhook", payload)
        return self._expect_dict("setWebhook", result)

    def delete_webhook(self, drop_pending_updates: bool = False) -> dict[str, Any]:
        result = self._call("deleteWebhook", {"drop_pending_updates": drop_pending_updates})
        return self._expect_dict("deleteWebhook", result)

    def get_updates(
        self,
        *,
        offset: int | None = None,
        limit: int = 100,
        timeout: int = 0,
        allowed_updates: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        payload: dict[str, Any] = {"limit": limit, "timeout": timeout}
        if offset is not None:
            payload["offset"] = offset
        if allowed_updates is not None:
            payload["allowed_updates"] = allowed_updates
        result = self._call(
            "getUpdates",
            payload,
            request_timeout=max(20.0, float(timeout) + 5.0),
        )
        return self._expect_list("getUpdates", result)

    def send_message(
        self,
        chat_id: int,
        text: str,
        reply_to_message_id: int | None = None,
        reply_markup: dict[str, Any] | str | None = None,
    ) -> dict[str, Any]:
        _validate_text_length(
            "sendMessage text",
            text,
            minimum=1,
            maximum=_MAX_MESSAGE_TEXT_CHARS,
        )
        payload: dict[str, Any] = {"chat_id": chat_id, "text": text}
        if reply_to_message_id is not None:
            payload["reply_parameters"] = {"message_id": reply_to_message_id}
        normalized_markup = _coerce_reply_markup(reply_markup)
        if normalized_markup is not None:
            payload["reply_markup"] = normalized_markup
        result = self._call("sendMessage", payload)
        return self._expect_dict("sendMessage", result)

    def edit_message_text(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        reply_markup: dict[str, Any] | str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text,
        }
        normalized_markup = _coerce_reply_markup(reply_markup)
        if normalized_markup is not None:
            payload["reply_markup"] = normalized_markup
        result = self._call("editMessageText", payload)
        return self._expect_dict("editMessageText", result)

    def send_photo(
        self, chat_id: int, photo: bytes, filename: str, caption: str | None = None
    ) -> dict[str, Any]:
        files = {"photo": (filename, photo)}
        data: dict[str, Any] = {"chat_id": str(chat_id)}
        if caption:
            data["caption"] = caption
        response = self._client.post(f"{self.base_url}/sendPhoto", data=data, files=files)
        response.raise_for_status()
        payload = response.json()
        if not payload.get("ok", False):
            raise TelegramApiError(payload.get("description", "Telegram Bot API returned ok=false"))
        result = payload.get("result")
        return result if isinstance(result, dict) else {"result": result}

    def send_document(
        self, chat_id: int, document: bytes, filename: str, caption: str | None = None
    ) -> dict[str, Any]:
        files = {"document": (filename, document)}
        data: dict[str, Any] = {"chat_id": str(chat_id)}
        if caption:
            data["caption"] = caption
        response = self._client.post(f"{self.base_url}/sendDocument", data=data, files=files)
        response.raise_for_status()
        payload = response.json()
        if not payload.get("ok", False):
            raise TelegramApiError(payload.get("description", "Telegram Bot API returned ok=false"))
        result = payload.get("result")
        return result if isinstance(result, dict) else {"result": result}

    def set_message_reaction(
        self, chat_id: int, message_id: int, emoji: str, is_big: bool = False
    ) -> dict[str, Any]:
        result = self._call(
            "setMessageReaction",
            {
                "chat_id": chat_id,
                "message_id": message_id,
                "reaction": [{"type": "emoji", "emoji": emoji}],
                "is_big": is_big,
            },
        )
        return self._expect_dict("setMessageReaction", result)

    def answer_callback_query(
        self, callback_query_id: str, text: str | None = None, show_alert: bool = False
    ) -> dict[str, Any]:
        if text is not None:
            _validate_text_length(
                "answerCallbackQuery text",
                text,
                minimum=0,
                maximum=_MAX_CALLBACK_ANSWER_TEXT_CHARS,
            )
        payload: dict[str, Any] = {"callback_query_id": callback_query_id, "show_alert": show_alert}
        if text:
            payload["text"] = text
        result = self._call("answerCallbackQuery", payload)
        return self._expect_dict("answerCallbackQuery", result)

    def delete_message(self, chat_id: int, message_id: int) -> dict[str, Any]:
        result = self._call("deleteMessage", {"chat_id": chat_id, "message_id": message_id})
        return self._expect_dict("deleteMessage", result)

    def pin_chat_message(
        self, chat_id: int, message_id: int, disable_notification: bool = False
    ) -> dict[str, Any]:
        result = self._call(
            "pinChatMessage",
            {
                "chat_id": chat_id,
                "message_id": message_id,
                "disable_notification": disable_notification,
            },
        )
        return self._expect_dict("pinChatMessage", result)

    def unpin_chat_message(self, chat_id: int, message_id: int) -> dict[str, Any]:
        result = self._call("unpinChatMessage", {"chat_id": chat_id, "message_id": message_id})
        return self._expect_dict("unpinChatMessage", result)

    def get_file(self, file_id: str) -> dict[str, Any]:
        result = self._call("getFile", {"file_id": file_id})
        return self._expect_dict("getFile", result)

    def download_file_bytes(self, file_path: str) -> bytes:
        response = self._client.get(f"{self.file_base_url}/{file_path.lstrip('/')}")
        response.raise_for_status()
        return response.content

    def download_file_to_path(self, file_path: str, target: Path) -> Path:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(self.download_file_bytes(file_path))
        return target
