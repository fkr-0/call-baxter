from __future__ import annotations

from typing import Any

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

_PROVIDER = "x"
_DEFAULT_BASE_URL = "https://api.x.com"


class XClient:
    def __init__(
        self,
        access_token: str,
        *,
        base_url: str = _DEFAULT_BASE_URL,
        transport: httpx.BaseTransport | None = None,
    ):
        self.access_token = access_token
        self.base_url = base_url.rstrip("/")
        self.transport = transport

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        json_payload: dict[str, Any] | None = None,
        files: dict[str, tuple[str, bytes, str]] | None = None,
        data: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        with httpx.Client(transport=self.transport, follow_redirects=True) as client:
            response = client.request(
                method,
                f"{self.base_url}{path}",
                headers={"Authorization": f"Bearer {self.access_token}"},
                json=json_payload,
                files=files,
                data=data,
                timeout=60.0,
            )
            response.raise_for_status()
            body = response.json()
        if not isinstance(body, dict):
            raise TypeError(f"X {path} expected an object response")
        return body

    def create_post(
        self,
        text: str,
        *,
        media_ids: list[str] | None = None,
        previous_post_id: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"text": text}
        if media_ids:
            payload["media"] = {"media_ids": media_ids}
        if previous_post_id:
            payload["edit_options"] = {"previous_post_id": previous_post_id}
        return self._request_json("POST", "/2/tweets", json_payload=payload)

    def delete_post(self, post_id: str) -> dict[str, Any]:
        return self._request_json("DELETE", f"/2/tweets/{post_id}")

    def upload_image(self, filename: str, content_type: str, data: bytes) -> str:
        body = self._request_json(
            "POST",
            "/2/media/upload",
            files={"media": (filename, data, content_type)},
            data={"media_category": "tweet_image"},
        )
        payload = body.get("data")
        if not isinstance(payload, dict) or payload.get("id") is None:
            raise TypeError("X media upload response has no data.id")
        return str(payload["id"])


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
        kind="x.create_post",
        description="Create a post on X",
        expects=ContextSpec(
            required=[ContextFieldSpec(name="text", type="string", description="Post text")],
            optional=[ContextFieldSpec(name="media_ids", type="array", description="Media IDs")],
        ),
    )


def _update_post_definition() -> ActionDefinition:
    return ActionDefinition(
        kind="x.update_post",
        description="Edit an eligible X post by creating the next version in its edit chain",
        expects=ContextSpec(
            required=[
                ContextFieldSpec(
                    name="previous_post_id",
                    type="string",
                    description="Current post ID in the X edit chain",
                ),
                ContextFieldSpec(name="text", type="string", description="Replacement post text"),
            ],
            optional=[ContextFieldSpec(name="media_ids", type="array", description="Media IDs")],
        ),
    )


def _delete_post_definition() -> ActionDefinition:
    return ActionDefinition(
        kind="x.delete_post",
        description="Delete a post on X",
        expects=ContextSpec(
            required=[ContextFieldSpec(name="post_id", type="string", description="Post ID")],
            optional=[],
        ),
    )


def _upload_media_definition() -> ActionDefinition:
    return ActionDefinition(
        kind="x.upload_media",
        description="Upload an image for a post on X",
        expects=ContextSpec(
            required=[
                ContextFieldSpec(name="filename", type="string", description="File name"),
                ContextFieldSpec(name="content_type", type="string", description="MIME type"),
                ContextFieldSpec(name="data", type="string", description="Bytes as latin-1 string"),
            ],
            optional=[],
        ),
    )


def _exec_create_post(action: ActionInvocation, config: dict[str, Any]) -> ActionResult:
    body = _build_client(config, action.args).create_post(
        str(action.args["text"]), media_ids=_string_list(action.args.get("media_ids"))
    )
    post_id = _post_id(body)
    return ActionResult(ok=True, code="x.post.created", outputs={"post_id": post_id})


def _exec_update_post(action: ActionInvocation, config: dict[str, Any]) -> ActionResult:
    previous_post_id = str(action.args["previous_post_id"])
    body = _build_client(config, action.args).create_post(
        str(action.args["text"]),
        media_ids=_string_list(action.args.get("media_ids")),
        previous_post_id=previous_post_id,
    )
    post_id = _post_id(body)
    return ActionResult(
        ok=True,
        code="x.post.updated",
        outputs={"post_id": post_id, "previous_post_id": previous_post_id},
    )


def _exec_delete_post(action: ActionInvocation, config: dict[str, Any]) -> ActionResult:
    post_id = str(action.args["post_id"])
    _build_client(config, action.args).delete_post(post_id)
    return ActionResult(ok=True, code="x.post.deleted", outputs={"post_id": post_id})


def _exec_upload_media(action: ActionInvocation, config: dict[str, Any]) -> ActionResult:
    raw = action.args["data"]
    data = raw.encode("latin-1") if isinstance(raw, str) else bytes(raw)
    media_id = _build_client(config, action.args).upload_image(
        str(action.args["filename"]), str(action.args["content_type"]), data
    )
    return ActionResult(ok=True, code="x.media.uploaded", outputs={"media_id": media_id})


def _publish_mirror(
    payloads: list[dict[str, Any]],
    mapping: PublicationMapping | None,
    is_edit: bool,
    action: ActionInvocation,
    config: dict[str, Any],
    _source_key: str,
) -> PublishOutcome:
    client = _build_client(config, action.args)
    replaced_remote_id: str | None = None
    if mapping is not None and is_edit:
        policy = str(action.args.get("edit_policy") or config.get("edit_policy") or "native")
        if policy == "ignore":
            return PublishOutcome(
                code="x.skipped",
                remote_id=mapping.remote_id,
                remote_uri=mapping.remote_uri,
                metadata=mapping.metadata,
                outputs={"reason": "edit_unsupported", "edit_policy": "ignore"},
            )
        if policy not in {"native", "replace"}:
            raise ValueError("X edit_policy must be 'native', 'ignore', or 'replace'")
        if policy == "replace":
            replaced_remote_id = mapping.remote_id
            client.delete_post(replaced_remote_id)

    text = combine_texts(payloads)
    downloaded, media_errors = download_telegram_media(payloads, action, config)
    media_ids: list[str] = []
    for media in downloaded[:4]:
        if not media.content_type.startswith("image/"):
            media_errors.append(f"unsupported_media_type:{media.content_type}")
            continue
        media_ids.append(client.upload_image(media.filename, media.content_type, media.data))
    previous_post_id = (
        mapping.remote_id
        if mapping is not None and is_edit and replaced_remote_id is None
        else None
    )
    body = client.create_post(
        text,
        media_ids=media_ids or None,
        previous_post_id=previous_post_id,
    )
    post_id = _post_id(body)
    if previous_post_id is not None:
        code = "x.post.updated"
    elif mapping is not None and is_edit:
        code = "x.post.replaced"
    else:
        code = "x.post.created"
    return PublishOutcome(
        code=code,
        remote_id=post_id,
        remote_uri=f"https://x.com/i/web/status/{post_id}",
        metadata=combine_mapping_metadata(mapping, {"media_errors": media_errors}),
        outputs={
            "media_count": len(media_ids),
            "media_errors": media_errors,
            "previous_post_id": previous_post_id,
            "replaced_remote_id": replaced_remote_id,
        },
    )


def _build_client(config: dict[str, Any], args: dict[str, Any]) -> XClient:
    access_token = args.get("access_token") or config.get("access_token")
    if not access_token:
        raise ValueError("X 'access_token' must be provided in args or plugin config")
    return XClient(
        str(access_token),
        base_url=str(args.get("base_url") or config.get("base_url") or _DEFAULT_BASE_URL),
        transport=args.get("http_transport") or config.get("http_transport"),
    )


def _post_id(body: dict[str, Any]) -> str:
    data = body.get("data")
    if not isinstance(data, dict) or data.get("id") is None:
        raise TypeError("X post response has no data.id")
    return str(data["id"])


def _string_list(value: Any) -> list[str] | None:
    if not isinstance(value, list):
        return None
    return [str(item) for item in value]
