from __future__ import annotations

import hashlib
from typing import Any
from urllib.parse import urlencode

import httpx
from call_baxter.context import ContextFieldSpec, ContextSpec
from call_baxter.models import ActionDefinition, ActionInvocation, ActionResult

from .common import (
    MIRROR_CONTRACT,
    REMOTE_MUTATION_CONTRACT,
    PublicationMapping,
    PublishOutcome,
    combine_mapping_metadata,
    combine_texts,
    download_telegram_media,
    execute_flush,
    execute_mirror,
    flush_action_definition,
    mirror_action_definition,
)

_PROVIDER = "mastodon"


class MastodonClient:
    def __init__(
        self,
        base_url: str,
        access_token: str,
        transport: httpx.BaseTransport | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.access_token = access_token
        self.transport = transport

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        headers: dict[str, str] | None = None,
        content: bytes | None = None,
        files: dict[str, tuple[str, bytes, str]] | None = None,
        data: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        request_headers = {"Authorization": f"Bearer {self.access_token}", **(headers or {})}
        with httpx.Client(transport=self.transport, follow_redirects=True) as client:
            response = client.request(
                method,
                f"{self.base_url}{path}",
                headers=request_headers,
                content=content,
                files=files,
                data=data,
                timeout=60.0,
            )
            response.raise_for_status()
            body = response.json()
        if not isinstance(body, dict):
            raise TypeError(f"Mastodon {path} expected an object response")
        return body

    def create_post(
        self,
        status: str,
        *,
        media_ids: list[str] | None = None,
        visibility: str | None = None,
        sensitive: bool | None = None,
        spoiler_text: str | None = None,
        language: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        fields = _status_fields(status, media_ids, visibility, sensitive, spoiler_text, language)
        headers = {"Content-Type": "application/x-www-form-urlencoded"}
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        return self._request_json(
            "POST",
            "/api/v1/statuses",
            headers=headers,
            content=urlencode(fields, doseq=True).encode("utf-8"),
        )

    def update_post(
        self,
        post_id: str,
        status: str,
        *,
        media_ids: list[str] | None = None,
        sensitive: bool | None = None,
        spoiler_text: str | None = None,
        language: str | None = None,
    ) -> dict[str, Any]:
        fields = _status_fields(status, media_ids, None, sensitive, spoiler_text, language)
        return self._request_json(
            "PUT",
            f"/api/v1/statuses/{post_id}",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            content=urlencode(fields, doseq=True).encode("utf-8"),
        )

    def delete_post(self, post_id: str) -> dict[str, Any]:
        return self._request_json("DELETE", f"/api/v1/statuses/{post_id}")

    def upload_media(
        self,
        filename: str,
        content_type: str,
        data: bytes,
        *,
        description: str | None = None,
    ) -> dict[str, Any]:
        form = {"description": description} if description else None
        return self._request_json(
            "POST",
            "/api/v2/media",
            files={"file": (filename, data, content_type)},
            data=form,
        )


def register(registry: Any, config: dict[str, Any] | None = None) -> None:
    cfg = config or {}
    registry.add_action_type(
        _create_post_definition(),
        execution_contract=REMOTE_MUTATION_CONTRACT,
        executor=lambda action, _runtime: _exec_create_post(action, cfg),
    )
    registry.add_action_type(
        _update_post_definition(),
        execution_contract=REMOTE_MUTATION_CONTRACT,
        executor=lambda action, _runtime: _exec_update_post(action, cfg),
    )
    registry.add_action_type(
        _delete_post_definition(),
        execution_contract=REMOTE_MUTATION_CONTRACT,
        executor=lambda action, _runtime: _exec_delete_post(action, cfg),
    )
    registry.add_action_type(
        _upload_media_definition(),
        execution_contract=REMOTE_MUTATION_CONTRACT,
        executor=lambda action, _runtime: _exec_upload_media(action, cfg),
    )
    registry.add_action_type(
        mirror_action_definition(_PROVIDER),
        execution_contract=MIRROR_CONTRACT,
        executor=lambda action, _runtime: execute_mirror(_PROVIDER, action, cfg, _publish_mirror),
    )
    registry.add_action_type(
        flush_action_definition(_PROVIDER),
        execution_contract=MIRROR_CONTRACT,
        executor=lambda action, _runtime: execute_flush(_PROVIDER, action, cfg, _publish_mirror),
    )


def _create_post_definition() -> ActionDefinition:
    return ActionDefinition(
        kind="mastodon.create_post",
        description="Create a Mastodon status",
        expects=ContextSpec(
            required=[ContextFieldSpec(name="text", type="string", description="Status text")],
            optional=_status_optional_fields(include_id=True),
        ),
    )


def _update_post_definition() -> ActionDefinition:
    return ActionDefinition(
        kind="mastodon.update_post",
        description="Edit an existing Mastodon status",
        expects=ContextSpec(
            required=[
                ContextFieldSpec(name="post_id", type="string", description="Status ID"),
                ContextFieldSpec(name="text", type="string", description="Status text"),
            ],
            optional=_status_optional_fields(include_id=False),
        ),
    )


def _delete_post_definition() -> ActionDefinition:
    return ActionDefinition(
        kind="mastodon.delete_post",
        description="Delete a Mastodon status",
        expects=ContextSpec(
            required=[ContextFieldSpec(name="post_id", type="string", description="Status ID")],
            optional=[],
        ),
    )


def _upload_media_definition() -> ActionDefinition:
    return ActionDefinition(
        kind="mastodon.upload_media",
        description="Upload media to Mastodon",
        expects=ContextSpec(
            required=[
                ContextFieldSpec(name="filename", type="string", description="File name"),
                ContextFieldSpec(name="content_type", type="string", description="MIME type"),
                ContextFieldSpec(name="data", type="string", description="Bytes as latin-1 string"),
            ],
            optional=[
                ContextFieldSpec(name="description", type="string", description="Alt text")
            ],
        ),
    )


def _status_optional_fields(*, include_id: bool) -> list[ContextFieldSpec]:
    fields = [
        ContextFieldSpec(name="media_ids", type="array", description="Media IDs"),
        ContextFieldSpec(name="visibility", type="string", description="Status visibility"),
        ContextFieldSpec(name="sensitive", type="boolean", description="Mark media sensitive"),
        ContextFieldSpec(name="spoiler_text", type="string", description="Content warning"),
        ContextFieldSpec(name="language", type="string", description="ISO language code"),
    ]
    if include_id:
        fields.append(
            ContextFieldSpec(
                name="idempotency_key", type="string", description="Create idempotency key"
            )
        )
    return fields


def _exec_create_post(action: ActionInvocation, config: dict[str, Any]) -> ActionResult:
    client = _build_client(config, action.args)
    body = client.create_post(
        str(action.args["text"]),
        media_ids=_string_list(action.args.get("media_ids")),
        visibility=_setting_str(action.args, config, "visibility"),
        sensitive=_setting_bool(action.args, config, "sensitive"),
        spoiler_text=_setting_str(action.args, config, "spoiler_text"),
        language=_setting_str(action.args, config, "language"),
        idempotency_key=_setting_str(action.args, config, "idempotency_key"),
    )
    return _status_result("mastodon.post.created", body)


def _exec_update_post(action: ActionInvocation, config: dict[str, Any]) -> ActionResult:
    client = _build_client(config, action.args)
    body = client.update_post(
        str(action.args["post_id"]),
        str(action.args["text"]),
        media_ids=_string_list(action.args.get("media_ids")),
        sensitive=_setting_bool(action.args, config, "sensitive"),
        spoiler_text=_setting_str(action.args, config, "spoiler_text"),
        language=_setting_str(action.args, config, "language"),
    )
    return _status_result("mastodon.post.updated", body)


def _exec_delete_post(action: ActionInvocation, config: dict[str, Any]) -> ActionResult:
    client = _build_client(config, action.args)
    client.delete_post(str(action.args["post_id"]))
    return ActionResult(
        ok=True,
        code="mastodon.post.deleted",
        outputs={"post_id": str(action.args["post_id"])},
    )


def _exec_upload_media(action: ActionInvocation, config: dict[str, Any]) -> ActionResult:
    client = _build_client(config, action.args)
    raw = action.args["data"]
    data = raw.encode("latin-1") if isinstance(raw, str) else bytes(raw)
    body = client.upload_media(
        str(action.args["filename"]),
        str(action.args["content_type"]),
        data,
        description=_setting_str(action.args, config, "description"),
    )
    return ActionResult(
        ok=True,
        code="mastodon.media.uploaded",
        outputs={"media_id": str(body["id"]), "url": body.get("url")},
    )


def _publish_mirror(
    payloads: list[dict[str, Any]],
    mapping: PublicationMapping | None,
    is_edit: bool,
    action: ActionInvocation,
    config: dict[str, Any],
    source_key: str,
) -> PublishOutcome:
    client = _build_client(config, action.args)
    text = combine_texts(payloads)
    downloaded, media_errors = download_telegram_media(payloads, action, config)
    media_ids: list[str] = []
    for media in downloaded:
        if not media.content_type.startswith("image/"):
            media_errors.append(f"unsupported_media_type:{media.content_type}")
            continue
        body = client.upload_media(media.filename, media.content_type, media.data)
        media_ids.append(str(body["id"]))

    if mapping is not None and is_edit:
        body = client.update_post(
            mapping.remote_id,
            text,
            media_ids=media_ids or None,
            sensitive=_setting_bool(action.args, config, "sensitive"),
            spoiler_text=_setting_str(action.args, config, "spoiler_text"),
            language=_setting_str(action.args, config, "language"),
        )
        code = "mastodon.post.updated"
    else:
        idempotency_key = hashlib.sha256(
            f"call-baxter:mastodon:{source_key}".encode()
        ).hexdigest()
        body = client.create_post(
            text,
            media_ids=media_ids or None,
            visibility=_setting_str(action.args, config, "visibility"),
            sensitive=_setting_bool(action.args, config, "sensitive"),
            spoiler_text=_setting_str(action.args, config, "spoiler_text"),
            language=_setting_str(action.args, config, "language"),
            idempotency_key=idempotency_key,
        )
        code = "mastodon.post.created"
    post_id = str(body["id"])
    remote_uri = str(body.get("url") or body.get("uri") or post_id)
    return PublishOutcome(
        code=code,
        remote_id=post_id,
        remote_uri=remote_uri,
        metadata=combine_mapping_metadata(mapping, {"media_errors": media_errors}),
        outputs={"media_count": len(media_ids), "media_errors": media_errors},
    )


def _build_client(config: dict[str, Any], args: dict[str, Any]) -> MastodonClient:
    base_url = args.get("base_url") or config.get("base_url")
    access_token = args.get("access_token") or config.get("access_token")
    if not base_url:
        raise ValueError("Mastodon 'base_url' must be provided in args or plugin config")
    if not access_token:
        raise ValueError("Mastodon 'access_token' must be provided in args or plugin config")
    return MastodonClient(
        str(base_url),
        str(access_token),
        transport=args.get("http_transport") or config.get("http_transport"),
    )


def _status_fields(
    status: str,
    media_ids: list[str] | None,
    visibility: str | None,
    sensitive: bool | None,
    spoiler_text: str | None,
    language: str | None,
) -> list[tuple[str, str]]:
    fields: list[tuple[str, str]] = [("status", status)]
    fields.extend(("media_ids[]", item) for item in media_ids or [])
    if visibility is not None:
        fields.append(("visibility", visibility))
    if sensitive is not None:
        fields.append(("sensitive", "true" if sensitive else "false"))
    if spoiler_text is not None:
        fields.append(("spoiler_text", spoiler_text))
    if language is not None:
        fields.append(("language", language))
    return fields


def _status_result(code: str, body: dict[str, Any]) -> ActionResult:
    return ActionResult(
        ok=True,
        code=code,
        outputs={
            "post_id": str(body["id"]),
            "url": body.get("url"),
            "uri": body.get("uri"),
        },
    )


def _setting_str(args: dict[str, Any], config: dict[str, Any], name: str) -> str | None:
    value = args.get(name) if args.get(name) is not None else config.get(name)
    return str(value) if value is not None else None


def _setting_bool(args: dict[str, Any], config: dict[str, Any], name: str) -> bool | None:
    value = args.get(name) if args.get(name) is not None else config.get(name)
    return bool(value) if value is not None else None


def _string_list(value: Any) -> list[str] | None:
    if not isinstance(value, list):
        return None
    return [str(item) for item in value]
