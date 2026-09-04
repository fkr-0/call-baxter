from __future__ import annotations

import re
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
    deterministic_remote_key,
    download_telegram_media,
    execute_flush,
    execute_mirror,
    flush_action_definition,
    mirror_action_definition,
    source_created_at,
)

_PROVIDER = "bluesky"
_POST_COLLECTION = "app.bsky.feed.post"
_DEFAULT_SERVICE_URL = "https://bsky.social"


class BlueskyClient:
    def __init__(self, service_url: str, transport: httpx.BaseTransport | None = None):
        self.service_url = service_url.rstrip("/")
        self.transport = transport

    def _request_json(
        self,
        method: str,
        xrpc_method: str,
        *,
        token: str | None = None,
        json_payload: dict[str, Any] | None = None,
        content: bytes | None = None,
        content_type: str | None = None,
    ) -> dict[str, Any]:
        headers: dict[str, str] = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if content_type:
            headers["Content-Type"] = content_type
        with httpx.Client(transport=self.transport, follow_redirects=True) as client:
            response = client.request(
                method,
                f"{self.service_url}/xrpc/{xrpc_method}",
                headers=headers,
                json=json_payload,
                content=content,
                timeout=60.0,
            )
            response.raise_for_status()
            body = response.json()
        if not isinstance(body, dict):
            raise TypeError(f"Bluesky {xrpc_method} expected an object response")
        return body

    def create_session(self, identifier: str, password: str) -> tuple[str, str]:
        body = self._request_json(
            "POST",
            "com.atproto.server.createSession",
            json_payload={"identifier": identifier, "password": password},
        )
        return str(body["accessJwt"]), str(body["did"])

    def upload_blob(self, token: str, data: bytes, content_type: str) -> dict[str, Any]:
        body = self._request_json(
            "POST",
            "com.atproto.repo.uploadBlob",
            token=token,
            content=data,
            content_type=content_type,
        )
        blob = body.get("blob")
        if not isinstance(blob, dict):
            raise TypeError("Bluesky uploadBlob response has no blob object")
        return blob

    def create_record(
        self,
        token: str,
        repo: str,
        record: dict[str, Any],
        *,
        rkey: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "repo": repo,
            "collection": _POST_COLLECTION,
            "record": record,
        }
        if rkey:
            payload["rkey"] = rkey
        return self._request_json(
            "POST", "com.atproto.repo.createRecord", token=token, json_payload=payload
        )

    def put_record(
        self, token: str, repo: str, rkey: str, record: dict[str, Any]
    ) -> dict[str, Any]:
        return self._request_json(
            "POST",
            "com.atproto.repo.putRecord",
            token=token,
            json_payload={
                "repo": repo,
                "collection": _POST_COLLECTION,
                "rkey": rkey,
                "record": record,
            },
        )

    def delete_record(self, token: str, repo: str, rkey: str) -> None:
        self._request_json(
            "POST",
            "com.atproto.repo.deleteRecord",
            token=token,
            json_payload={"repo": repo, "collection": _POST_COLLECTION, "rkey": rkey},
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
        _upload_blob_definition(),
        execution_contract=REMOTE_MUTATION_CONTRACT,
        executor=lambda action, _runtime: _exec_upload_blob(action, cfg),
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
        kind="bluesky.create_post",
        description="Create a Bluesky post through the authenticated user's PDS",
        expects=ContextSpec(
            required=[ContextFieldSpec(name="text", type="string", description="Post text")],
            optional=[
                ContextFieldSpec(name="created_at", type="string", description="ISO timestamp"),
                ContextFieldSpec(name="langs", type="array", description="BCP-47 language tags"),
                ContextFieldSpec(name="embed", type="object", description="AT Protocol embed"),
                ContextFieldSpec(name="rkey", type="string", description="Optional record key"),
            ],
        ),
    )


def _update_post_definition() -> ActionDefinition:
    return ActionDefinition(
        kind="bluesky.update_post",
        description="Upsert a Bluesky post record at a known record key",
        expects=ContextSpec(
            required=[
                ContextFieldSpec(name="rkey", type="string", description="Post record key"),
                ContextFieldSpec(name="text", type="string", description="Post text"),
            ],
            optional=[
                ContextFieldSpec(name="created_at", type="string", description="ISO timestamp"),
                ContextFieldSpec(name="langs", type="array", description="BCP-47 language tags"),
                ContextFieldSpec(name="embed", type="object", description="AT Protocol embed"),
            ],
        ),
    )


def _delete_post_definition() -> ActionDefinition:
    return ActionDefinition(
        kind="bluesky.delete_post",
        description="Delete a Bluesky post record",
        expects=ContextSpec(
            required=[ContextFieldSpec(name="rkey", type="string", description="Post record key")],
            optional=[],
        ),
    )


def _upload_blob_definition() -> ActionDefinition:
    return ActionDefinition(
        kind="bluesky.upload_blob",
        description="Upload a blob to the authenticated Bluesky PDS",
        expects=ContextSpec(
            required=[
                ContextFieldSpec(name="data", type="string", description="Bytes as latin-1 string"),
                ContextFieldSpec(name="content_type", type="string", description="MIME type"),
            ],
            optional=[],
        ),
    )


def _exec_create_post(action: ActionInvocation, config: dict[str, Any]) -> ActionResult:
    client, token, repo = _build_client_and_auth(config, action.args)
    record = _build_record(
        str(action.args["text"]),
        created_at=action.args.get("created_at"),
        langs=action.args.get("langs"),
        embed=action.args.get("embed"),
    )
    body = client.create_record(token, repo, record, rkey=_optional_str(action.args.get("rkey")))
    return ActionResult(
        ok=True,
        code="bluesky.post.created",
        outputs={"uri": str(body["uri"]), "cid": str(body["cid"])},
    )


def _exec_update_post(action: ActionInvocation, config: dict[str, Any]) -> ActionResult:
    client, token, repo = _build_client_and_auth(config, action.args)
    rkey = str(action.args["rkey"])
    record = _build_record(
        str(action.args["text"]),
        created_at=action.args.get("created_at"),
        langs=action.args.get("langs"),
        embed=action.args.get("embed"),
    )
    body = client.put_record(token, repo, rkey, record)
    return ActionResult(
        ok=True,
        code="bluesky.post.updated",
        outputs={"uri": str(body["uri"]), "cid": str(body["cid"]), "rkey": rkey},
    )


def _exec_delete_post(action: ActionInvocation, config: dict[str, Any]) -> ActionResult:
    client, token, repo = _build_client_and_auth(config, action.args)
    rkey = str(action.args["rkey"])
    client.delete_record(token, repo, rkey)
    return ActionResult(ok=True, code="bluesky.post.deleted", outputs={"rkey": rkey})


def _exec_upload_blob(action: ActionInvocation, config: dict[str, Any]) -> ActionResult:
    client, token, _repo = _build_client_and_auth(config, action.args)
    raw = action.args["data"]
    data = raw.encode("latin-1") if isinstance(raw, str) else bytes(raw)
    blob = client.upload_blob(token, data, str(action.args["content_type"]))
    return ActionResult(ok=True, code="bluesky.blob.uploaded", outputs={"blob": blob})


def _publish_mirror(
    payloads: list[dict[str, Any]],
    mapping: PublicationMapping | None,
    is_edit: bool,
    action: ActionInvocation,
    config: dict[str, Any],
    source_key: str,
) -> PublishOutcome:
    client, token, repo = _build_client_and_auth(config, action.args)
    text = combine_texts(payloads)
    downloaded, media_errors = download_telegram_media(payloads, action, config)
    images: list[dict[str, Any]] = []
    for media in downloaded[:4]:
        if not media.content_type.startswith("image/"):
            media_errors.append(f"unsupported_media_type:{media.content_type}")
            continue
        if len(media.data) > 1_000_000:
            message = f"image_too_large:{media.filename}:{len(media.data)}"
            if bool(action.args.get("media_required", config.get("media_required", False))):
                raise ValueError(message)
            media_errors.append(message)
            continue
        images.append(
            {
                "alt": "",
                "image": client.upload_blob(token, media.data, media.content_type),
            }
        )
    created_at = str(
        (mapping.metadata.get("created_at") if mapping is not None else None)
        or source_created_at(payloads)
    )
    embed = {"$type": "app.bsky.embed.images", "images": images} if images else None
    record = _build_record(text, created_at=created_at, embed=embed)
    rkey = mapping.remote_rkey if mapping and mapping.remote_rkey else deterministic_remote_key(
        _PROVIDER, source_key
    )
    body = client.put_record(token, repo, rkey, record)
    uri = str(body["uri"])
    cid = str(body["cid"])
    code = "bluesky.post.updated" if mapping is not None or is_edit else "bluesky.post.created"
    return PublishOutcome(
        code=code,
        remote_id=uri,
        remote_uri=uri,
        remote_cid=cid,
        remote_rkey=rkey,
        metadata=combine_mapping_metadata(
            mapping,
            {"created_at": created_at, "media_errors": media_errors, "repo": repo},
        ),
        outputs={
            "cid": cid,
            "rkey": rkey,
            "media_count": len(images),
            "media_errors": media_errors,
        },
    )


def _build_record(
    text: str,
    *,
    created_at: Any = None,
    langs: Any = None,
    embed: Any = None,
) -> dict[str, Any]:
    record: dict[str, Any] = {
        "$type": _POST_COLLECTION,
        "text": text,
        "createdAt": str(created_at or source_created_at([])),
    }
    facets = _link_facets(text)
    if facets:
        record["facets"] = facets
    if isinstance(langs, list) and langs:
        record["langs"] = [str(item) for item in langs]
    if isinstance(embed, dict):
        record["embed"] = embed
    return record


def _link_facets(text: str) -> list[dict[str, Any]]:
    facets: list[dict[str, Any]] = []
    for match in re.finditer(r"https?://[^\s<>()]+", text):
        url = match.group(0).rstrip(".,;:!?)\"]}")
        char_end = match.start() + len(url)
        byte_start = len(text[: match.start()].encode("utf-8"))
        byte_end = len(text[:char_end].encode("utf-8"))
        facets.append(
            {
                "index": {"byteStart": byte_start, "byteEnd": byte_end},
                "features": [
                    {"$type": "app.bsky.richtext.facet#link", "uri": url}
                ],
            }
        )
    return facets


def _build_client_and_auth(
    config: dict[str, Any], args: dict[str, Any]
) -> tuple[BlueskyClient, str, str]:
    service_url = str(args.get("service_url") or config.get("service_url") or _DEFAULT_SERVICE_URL)
    client = BlueskyClient(
        service_url,
        transport=args.get("http_transport") or config.get("http_transport"),
    )
    token = args.get("access_token") or config.get("access_token")
    repo = args.get("repo") or config.get("repo")
    if token and repo:
        return client, str(token), str(repo)
    identifier = args.get("identifier") or config.get("identifier")
    app_password = args.get("app_password") or config.get("app_password")
    if not identifier or not app_password:
        raise ValueError(
            "Bluesky requires access_token + repo or identifier + app_password in args/plugin config"
        )
    session_token, did = client.create_session(str(identifier), str(app_password))
    return client, session_token, did


def _optional_str(value: Any) -> str | None:
    return str(value) if value is not None else None
