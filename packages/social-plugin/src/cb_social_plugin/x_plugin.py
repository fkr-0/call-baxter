from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx
from call_baxter.context import ContextFieldSpec, ContextSpec
from call_baxter.models import ActionDefinition, ActionInvocation, ActionResult

from .common import (
    MIRROR_CONTRACT,
    REMOTE_MUTATION_CONTRACT,
    PublicationAttempt,
    PublicationMapping,
    PublishOutcome,
    SocialMirrorStateStore,
    combine_mapping_metadata,
    combine_texts,
    download_telegram_media,
    execute_flush,
    execute_mirror,
    flush_action_definition,
    mirror_action_definition,
    payload_source_version,
    publication_payload_fingerprint,
)

_PROVIDER = "x"
_DEFAULT_BASE_URL = "https://api.x.com"


class XMirrorRecoveryRequired(RuntimeError):
    """An X mutation may have committed remotely but cannot yet be proven locally."""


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
        params: dict[str, str | int] | None = None,
    ) -> dict[str, Any]:
        with httpx.Client(transport=self.transport, follow_redirects=True) as client:
            response = client.request(
                method,
                f"{self.base_url}{path}",
                headers={"Authorization": f"Bearer {self.access_token}"},
                json=json_payload,
                files=files,
                data=data,
                params=params,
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

    def get_me(self) -> dict[str, Any]:
        return self._request_json("GET", "/2/users/me")

    def get_recent_posts(self, user_id: str, *, start_time: str) -> list[dict[str, Any]]:
        body = self._request_json(
            "GET",
            f"/2/users/{user_id}/tweets",
            params={
                "max_results": 10,
                "start_time": start_time,
                "post.fields": "created_at",
            },
        )
        data = body.get("data") or []
        if not isinstance(data, list):
            raise TypeError("X user timeline response has non-array data")
        return [item for item in data if isinstance(item, dict)]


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
        description="Edit an existing post on X using edit_options.previous_post_id",
        expects=ContextSpec(
            required=[
                ContextFieldSpec(name="post_id", type="string", description="Previous Post ID"),
                ContextFieldSpec(name="text", type="string", description="Updated post text"),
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


def _exec_delete_post(action: ActionInvocation, config: dict[str, Any]) -> ActionResult:
    post_id = str(action.args["post_id"])
    _build_client(config, action.args).delete_post(post_id)
    return ActionResult(ok=True, code="x.post.deleted", outputs={"post_id": post_id})


def _exec_update_post(action: ActionInvocation, config: dict[str, Any]) -> ActionResult:
    previous_post_id = str(action.args["post_id"])
    body = _build_client(config, action.args).create_post(
        str(action.args["text"]),
        media_ids=_string_list(action.args.get("media_ids")),
        previous_post_id=previous_post_id,
    )
    post_id = _post_id(body)
    return ActionResult(
        ok=True,
        code="x.post.updated",
        outputs={
            "post_id": post_id,
            "previous_post_id": previous_post_id,
            "edit_history_post_ids": _edit_history_ids(body),
        },
    )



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
    source_key: str,
) -> PublishOutcome:
    client = _build_client(config, action.args)
    state_path = action.args.get("state_db_path") or config.get("state_db_path")
    store = SocialMirrorStateStore(str(state_path)) if state_path else None
    source_version = max((payload_source_version(item) for item in payloads), default=0)
    previous_post_id: str | None = None
    replaced_remote_id: str | None = None
    edit_policy = "create"
    if mapping is not None and is_edit:
        edit_policy = str(action.args.get("edit_policy") or config.get("edit_policy") or "ignore")
        if edit_policy == "ignore":
            return PublishOutcome(
                code="x.skipped",
                remote_id=mapping.remote_id,
                remote_uri=mapping.remote_uri,
                metadata=mapping.metadata,
                outputs={"reason": "edit_unsupported", "edit_policy": "ignore"},
            )
        if edit_policy == "native":
            previous_post_id = mapping.remote_id
        elif edit_policy == "replace":
            replaced_remote_id = mapping.remote_id
        else:
            raise ValueError("X edit_policy must be 'ignore', 'replace', or 'native'")

    text = combine_texts(payloads)
    fingerprint = publication_payload_fingerprint(
        {
            "payloads": payloads,
            "text": text,
            "edit_policy": edit_policy,
            "previous_post_id": previous_post_id,
            "replaced_remote_id": replaced_remote_id,
        }
    )
    if store is not None:
        existing_attempt = store.get_attempt(_PROVIDER, source_key, source_version)
        if existing_attempt is not None:
            return _recover_attempt(
                client,
                store,
                existing_attempt,
                fingerprint=fingerprint,
                mapping=mapping,
            )

    downloaded, media_errors = download_telegram_media(payloads, action, config)
    prior_media_ids = _mapping_media_ids(mapping)
    media_ids: list[str] = []
    for media in downloaded[:4]:
        if not media.content_type.startswith("image/"):
            media_errors.append(f"unsupported_media_type:{media.content_type}")
            continue
        media_ids.append(client.upload_image(media.filename, media.content_type, media.data))
    if not media_ids and previous_post_id:
        media_ids = prior_media_ids

    if store is not None:
        attempt, created = store.begin_attempt(
            _PROVIDER,
            source_key,
            source_version,
            fingerprint=fingerprint,
            expected_text=text,
            previous_remote_id=previous_post_id,
        )
        if not created:
            return _recover_attempt(
                client,
                store,
                attempt,
                fingerprint=fingerprint,
                mapping=mapping,
            )
    try:
        if replaced_remote_id is not None:
            client.delete_post(replaced_remote_id)
        body = client.create_post(
            text,
            media_ids=media_ids or None,
            previous_post_id=previous_post_id,
        )
    except httpx.HTTPStatusError as exc:
        if store is not None and exc.response.status_code < 500:
            store.delete_attempt(_PROVIDER, source_key, source_version)
        raise
    post_id = _post_id(body)
    remote_uri = f"https://x.com/i/web/status/{post_id}"
    if store is not None:
        store.record_attempt_remote(
            _PROVIDER,
            source_key,
            source_version,
            remote_id=post_id,
            remote_uri=remote_uri,
        )
    if previous_post_id is not None:
        code = "x.post.updated"
    elif replaced_remote_id is not None:
        code = "x.post.replaced"
    else:
        code = "x.post.created"
    return PublishOutcome(
        code=code,
        remote_id=post_id,
        remote_uri=remote_uri,
        metadata=combine_mapping_metadata(
            mapping,
            {
                "media_errors": media_errors,
                "media_ids": media_ids,
                "edit_history_post_ids": _edit_history_ids(body),
            },
        ),
        outputs={
            "media_count": len(media_ids),
            "media_errors": media_errors,
            "previous_post_id": previous_post_id,
            "replaced_remote_id": replaced_remote_id,
            "edit_history_post_ids": _edit_history_ids(body),
        },
    )


def _recover_attempt(
    client: XClient,
    store: SocialMirrorStateStore,
    attempt: PublicationAttempt,
    *,
    fingerprint: str,
    mapping: PublicationMapping | None,
) -> PublishOutcome:
    if attempt.fingerprint != fingerprint:
        raise XMirrorRecoveryRequired(
            "X mirror has an in-flight attempt whose payload no longer matches; refusing another POST"
        )
    if attempt.remote_id is not None:
        return _recovered_outcome(attempt, mapping, recovery="durable_receipt")

    try:
        me = client.get_me()
        data = me.get("data")
        if not isinstance(data, dict) or data.get("id") is None:
            raise TypeError("X authenticated-user response has no data.id")
        start_time = datetime.fromtimestamp(max(0.0, attempt.started_at - 10.0), tz=UTC)
        recent = client.get_recent_posts(
            str(data["id"]),
            start_time=start_time.isoformat(timespec="seconds").replace("+00:00", "Z"),
        )
    except Exception as exc:
        raise XMirrorRecoveryRequired(
            "X mirror has an uncertain remote commit and automatic read-only reconciliation failed; "
            "refusing another POST"
        ) from exc

    candidates = [item for item in recent if str(item.get("text") or "") == attempt.expected_text]
    if attempt.previous_remote_id is not None:
        candidates = [
            item
            for item in candidates
            if attempt.previous_remote_id in _post_edit_history_ids(item)
        ]
    if len(candidates) != 1:
        raise XMirrorRecoveryRequired(
            "X mirror has an uncertain remote commit and reconciliation did not find exactly one "
            f"matching post (matches={len(candidates)}); refusing another POST"
        )

    post_id = str(candidates[0]["id"])
    remote_uri = f"https://x.com/i/web/status/{post_id}"
    store.record_attempt_remote(
        attempt.provider,
        attempt.source_key,
        attempt.source_version,
        remote_id=post_id,
        remote_uri=remote_uri,
    )
    recovered = PublicationAttempt(
        provider=attempt.provider,
        source_key=attempt.source_key,
        source_version=attempt.source_version,
        fingerprint=attempt.fingerprint,
        expected_text=attempt.expected_text,
        previous_remote_id=attempt.previous_remote_id,
        remote_id=post_id,
        remote_uri=remote_uri,
        started_at=attempt.started_at,
    )
    return _recovered_outcome(recovered, mapping, recovery="timeline_reconciliation")


def _recovered_outcome(
    attempt: PublicationAttempt,
    mapping: PublicationMapping | None,
    *,
    recovery: str,
) -> PublishOutcome:
    if attempt.remote_id is None:
        raise XMirrorRecoveryRequired("X recovery attempt has no remote post ID")
    return PublishOutcome(
        code="x.post.recovered",
        remote_id=attempt.remote_id,
        remote_uri=attempt.remote_uri or f"https://x.com/i/web/status/{attempt.remote_id}",
        metadata=combine_mapping_metadata(mapping, {"recovery": recovery}),
        outputs={"recovery": recovery, "previous_post_id": attempt.previous_remote_id},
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


def _edit_history_ids(body: dict[str, Any]) -> list[str]:
    data = body.get("data")
    return _post_edit_history_ids(data) if isinstance(data, dict) else []


def _post_edit_history_ids(post: dict[str, Any]) -> list[str]:
    value = post.get("edit_history_post_ids") or post.get("edit_history_tweet_ids") or []
    return [str(item) for item in value] if isinstance(value, list) else []


def _mapping_media_ids(mapping: PublicationMapping | None) -> list[str]:
    if mapping is None:
        return []
    value = mapping.metadata.get("media_ids")
    return [str(item) for item in value] if isinstance(value, list) else []


def _string_list(value: Any) -> list[str] | None:
    if not isinstance(value, list):
        return None
    return [str(item) for item in value]
