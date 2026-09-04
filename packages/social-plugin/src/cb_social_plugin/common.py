from __future__ import annotations

import hashlib
import importlib
import json
import os
import re
import sqlite3
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from call_baxter.context import ContextFieldSpec, ContextSpec
from call_baxter.models import (
    ActionDefinition,
    ActionExecutionContract,
    ActionInvocation,
    ActionResult,
)

REMOTE_MUTATION_CONTRACT = ActionExecutionContract(
    replay_safety="non_idempotent",
    side_effect_scope="external",
    authorization_scope="runtime_external",
    idempotency="unsupported",
    retry_safety="unsafe",
)

MIRROR_CONTRACT = ActionExecutionContract(
    replay_safety="unknown",
    side_effect_scope="external",
    authorization_scope="runtime_external",
    idempotency="unknown",
    retry_safety="unknown",
)


@dataclass(frozen=True)
class TelegramFileGateway:
    get_file: Callable[[str], dict[str, Any]]
    download_file_bytes: Callable[[str], bytes]
    close: Callable[[], None] | None = None


@dataclass(frozen=True)
class DownloadedMedia:
    media_type: str
    filename: str
    content_type: str
    data: bytes
    file_unique_id: str | None = None


@dataclass(frozen=True)
class PublicationMapping:
    provider: str
    source_key: str
    remote_id: str
    remote_uri: str | None
    remote_cid: str | None
    remote_rkey: str | None
    source_version: int
    metadata: dict[str, Any]


@dataclass(frozen=True)
class PublicationAttempt:
    provider: str
    source_key: str
    source_version: int
    fingerprint: str
    expected_text: str
    previous_remote_id: str | None
    remote_id: str | None
    remote_uri: str | None
    started_at: float


@dataclass(frozen=True)
class PublishOutcome:
    code: str
    remote_id: str
    remote_uri: str | None = None
    remote_cid: str | None = None
    remote_rkey: str | None = None
    metadata: dict[str, Any] | None = None
    outputs: dict[str, Any] | None = None


PublishCallback = Callable[
    [list[dict[str, Any]], PublicationMapping | None, bool, ActionInvocation, dict[str, Any], str],
    PublishOutcome,
]


class SocialMirrorStateStore:
    def __init__(self, path: str):
        self.path = Path(path).expanduser()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        return conn

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _initialize(self) -> None:
        with self._connection() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS social_publications (
                    provider TEXT NOT NULL,
                    source_key TEXT NOT NULL,
                    remote_id TEXT NOT NULL,
                    remote_uri TEXT,
                    remote_cid TEXT,
                    remote_rkey TEXT,
                    source_version INTEGER NOT NULL,
                    metadata_json TEXT NOT NULL,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (provider, source_key)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS social_publish_attempts (
                    provider TEXT NOT NULL,
                    source_key TEXT NOT NULL,
                    source_version INTEGER NOT NULL,
                    fingerprint TEXT NOT NULL,
                    expected_text TEXT NOT NULL,
                    previous_remote_id TEXT,
                    remote_id TEXT,
                    remote_uri TEXT,
                    started_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (provider, source_key, source_version)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS social_media_groups (
                    provider TEXT NOT NULL,
                    source_key TEXT NOT NULL,
                    due_at REAL NOT NULL,
                    payloads_json TEXT NOT NULL,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (provider, source_key)
                )
                """
            )

    def get_mapping(self, provider: str, source_key: str) -> PublicationMapping | None:
        with self._connection() as conn:
            row = conn.execute(
                "SELECT * FROM social_publications WHERE provider = ? AND source_key = ?",
                (provider, source_key),
            ).fetchone()
        if row is None:
            return None
        return PublicationMapping(
            provider=str(row["provider"]),
            source_key=str(row["source_key"]),
            remote_id=str(row["remote_id"]),
            remote_uri=str(row["remote_uri"]) if row["remote_uri"] is not None else None,
            remote_cid=str(row["remote_cid"]) if row["remote_cid"] is not None else None,
            remote_rkey=str(row["remote_rkey"]) if row["remote_rkey"] is not None else None,
            source_version=int(row["source_version"]),
            metadata=json.loads(str(row["metadata_json"])),
        )

    def put_mapping(
        self,
        provider: str,
        source_key: str,
        outcome: PublishOutcome,
        source_version: int,
    ) -> None:
        metadata = outcome.metadata or {}
        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO social_publications (
                    provider, source_key, remote_id, remote_uri, remote_cid, remote_rkey,
                    source_version, metadata_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(provider, source_key) DO UPDATE SET
                    remote_id = excluded.remote_id,
                    remote_uri = excluded.remote_uri,
                    remote_cid = excluded.remote_cid,
                    remote_rkey = excluded.remote_rkey,
                    source_version = excluded.source_version,
                    metadata_json = excluded.metadata_json,
                    updated_at = excluded.updated_at
                """,
                (
                    provider,
                    source_key,
                    outcome.remote_id,
                    outcome.remote_uri,
                    outcome.remote_cid,
                    outcome.remote_rkey,
                    source_version,
                    json.dumps(metadata, sort_keys=True, separators=(",", ":")),
                    time.time(),
                ),
            )
            conn.execute(
                "DELETE FROM social_publish_attempts "
                "WHERE provider = ? AND source_key = ? AND source_version <= ?",
                (provider, source_key, source_version),
            )

    def get_attempt(
        self, provider: str, source_key: str, source_version: int
    ) -> PublicationAttempt | None:
        with self._connection() as conn:
            row = conn.execute(
                "SELECT * FROM social_publish_attempts "
                "WHERE provider = ? AND source_key = ? AND source_version = ?",
                (provider, source_key, source_version),
            ).fetchone()
        return _publication_attempt_from_row(row) if row is not None else None

    def begin_attempt(
        self,
        provider: str,
        source_key: str,
        source_version: int,
        *,
        fingerprint: str,
        expected_text: str,
        previous_remote_id: str | None,
        started_at: float | None = None,
    ) -> tuple[PublicationAttempt, bool]:
        now = time.time() if started_at is None else float(started_at)
        with self._connection() as conn:
            cursor = conn.execute(
                """
                INSERT OR IGNORE INTO social_publish_attempts (
                    provider, source_key, source_version, fingerprint, expected_text,
                    previous_remote_id, remote_id, remote_uri, started_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, NULL, NULL, ?, ?)
                """,
                (
                    provider,
                    source_key,
                    source_version,
                    fingerprint,
                    expected_text,
                    previous_remote_id,
                    now,
                    now,
                ),
            )
            created = cursor.rowcount == 1
            row = conn.execute(
                "SELECT * FROM social_publish_attempts "
                "WHERE provider = ? AND source_key = ? AND source_version = ?",
                (provider, source_key, source_version),
            ).fetchone()
        if row is None:
            raise RuntimeError("failed to persist social publication attempt")
        attempt = _publication_attempt_from_row(row)
        if attempt.fingerprint != fingerprint:
            raise ValueError(
                "publication attempt fingerprint changed for the same provider/source/version"
            )
        return attempt, created

    def record_attempt_remote(
        self,
        provider: str,
        source_key: str,
        source_version: int,
        *,
        remote_id: str,
        remote_uri: str | None,
    ) -> None:
        with self._connection() as conn:
            cursor = conn.execute(
                """
                UPDATE social_publish_attempts
                SET remote_id = ?, remote_uri = ?, updated_at = ?
                WHERE provider = ? AND source_key = ? AND source_version = ?
                """,
                (
                    remote_id,
                    remote_uri,
                    time.time(),
                    provider,
                    source_key,
                    source_version,
                ),
            )
        if cursor.rowcount != 1:
            raise KeyError(
                f"unknown publication attempt: {provider}/{source_key}/{source_version}"
            )

    def delete_attempt(self, provider: str, source_key: str, source_version: int) -> None:
        with self._connection() as conn:
            conn.execute(
                "DELETE FROM social_publish_attempts "
                "WHERE provider = ? AND source_key = ? AND source_version = ?",
                (provider, source_key, source_version),
            )

    def stage_payload(
        self,
        provider: str,
        source_key: str,
        payload: dict[str, Any],
        *,
        due_at: float,
    ) -> tuple[int, float]:
        with self._connection() as conn:
            row = conn.execute(
                "SELECT payloads_json, due_at FROM social_media_groups "
                "WHERE provider = ? AND source_key = ?",
                (provider, source_key),
            ).fetchone()
            payloads = json.loads(str(row["payloads_json"])) if row is not None else []
            encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
            existing = {
                json.dumps(item, sort_keys=True, separators=(",", ":")) for item in payloads
            }
            if encoded not in existing:
                payloads.append(payload)
            effective_due = max(float(row["due_at"]), due_at) if row is not None else due_at
            conn.execute(
                """
                INSERT INTO social_media_groups (
                    provider, source_key, due_at, payloads_json, updated_at
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(provider, source_key) DO UPDATE SET
                    due_at = excluded.due_at,
                    payloads_json = excluded.payloads_json,
                    updated_at = excluded.updated_at
                """,
                (
                    provider,
                    source_key,
                    effective_due,
                    json.dumps(payloads, sort_keys=True, separators=(",", ":")),
                    time.time(),
                ),
            )
        return len(payloads), effective_due

    def due_groups(self, provider: str, now_epoch: float) -> list[tuple[str, list[dict[str, Any]]]]:
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT source_key, payloads_json FROM social_media_groups "
                "WHERE provider = ? AND due_at <= ? ORDER BY due_at, source_key",
                (provider, now_epoch),
            ).fetchall()
        return [
            (str(row["source_key"]), list(json.loads(str(row["payloads_json"]))))
            for row in rows
        ]

    def delete_group(self, provider: str, source_key: str) -> None:
        with self._connection() as conn:
            conn.execute(
                "DELETE FROM social_media_groups WHERE provider = ? AND source_key = ?",
                (provider, source_key),
            )


def mirror_action_definition(provider: str) -> ActionDefinition:
    return ActionDefinition(
        kind=f"{provider}.mirror_telegram_message",
        description=(
            f"Mirror a Telegram message or update to {provider}, with durable mapping and "
            "optional media-group staging"
        ),
        expects=ContextSpec(
            required=[],
            optional=[
                ContextFieldSpec(name="update", type="object", description="Telegram update"),
                ContextFieldSpec(name="message", type="object", description="Telegram message"),
                ContextFieldSpec(
                    name="required_hashtag", type="string", description="Required hashtag"
                ),
                ContextFieldSpec(
                    name="state_db_path", type="string", description="Social mirror state DB"
                ),
                ContextFieldSpec(
                    name="media_group_wait_seconds",
                    type="number",
                    description="How long to stage Telegram media groups",
                ),
                ContextFieldSpec(name="dry_run", type="boolean", description="Do not publish"),
                ContextFieldSpec(
                    name="edit_policy",
                    type="string",
                    description="Provider-specific handling for Telegram edits",
                ),
                ContextFieldSpec(
                    name="telegram_gateway_factory",
                    type="string",
                    description="Optional Telegram file gateway factory module:symbol",
                ),
                ContextFieldSpec(
                    name="telegram_bot_token",
                    type="string",
                    description="Telegram bot token used only for downloading mirrored media",
                ),
                ContextFieldSpec(
                    name="media_required",
                    type="boolean",
                    description="Fail rather than omit Telegram media when it cannot be downloaded",
                ),
                ContextFieldSpec(
                    name="now_epoch",
                    type="number",
                    description="Clock override for deterministic tests and scheduled flushes",
                ),
            ],
        ),
    )


def flush_action_definition(provider: str) -> ActionDefinition:
    return ActionDefinition(
        kind=f"{provider}.flush_due_media_groups",
        description=f"Publish due staged Telegram media groups to {provider}",
        expects=ContextSpec(
            required=[],
            optional=[
                ContextFieldSpec(
                    name="state_db_path", type="string", description="Social mirror state DB"
                ),
                ContextFieldSpec(name="dry_run", type="boolean", description="Do not publish"),
                ContextFieldSpec(
                    name="now_epoch", type="number", description="Current time override"
                ),
            ],
        ),
    )


def execute_mirror(
    provider: str,
    action: ActionInvocation,
    config: dict[str, Any],
    publisher: PublishCallback,
) -> ActionResult:
    payload = action.args.get("update") or action.args.get("message") or {}
    if not isinstance(payload, dict):
        raise TypeError("mirror update/message must be an object")
    message = resolve_message(payload)
    text = extract_message_text(payload)
    media = collect_supported_media(message)
    if not text.strip() and not media:
        return ActionResult(ok=True, code=f"{provider}.skipped", outputs={"reason": "empty_message"})

    required_hashtag = action.args.get("required_hashtag", config.get("required_hashtag"))
    if required_hashtag and str(required_hashtag).casefold() not in {
        tag.casefold() for tag in extract_hashtags(text)
    }:
        return ActionResult(
            ok=True,
            code=f"{provider}.skipped",
            outputs={"reason": "required_hashtag_missing"},
        )

    state_path = action.args.get("state_db_path") or config.get("state_db_path")
    store = SocialMirrorStateStore(str(state_path)) if state_path else None
    source_key = message_source_key(message)
    media_group_id = message.get("media_group_id")
    if media_group_id is not None:
        source_key = media_group_source_key(message, str(media_group_id))
        wait_seconds = float(
            action.args.get("media_group_wait_seconds")
            or config.get("media_group_wait_seconds")
            or 0.0
        )
        if wait_seconds > 0:
            if store is None:
                raise ValueError(
                    f"{provider} media-group staging requires state_db_path in args or plugin config"
                )
            part_count, due_at = store.stage_payload(
                provider,
                source_key,
                payload,
                due_at=_now_epoch(action.args) + wait_seconds,
            )
            return ActionResult(
                ok=True,
                code=f"{provider}.deferred",
                outputs={
                    "publication_key": source_key,
                    "part_count": part_count,
                    "due_at": due_at,
                    "media_group_id": str(media_group_id),
                },
            )

    if bool(action.args.get("dry_run", config.get("dry_run", False))):
        return ActionResult(
            ok=True,
            code=f"{provider}.dry_run",
            outputs={
                "publication_key": source_key,
                "text": text,
                "media_count": len(media),
                "is_edit": is_edit_payload(payload),
            },
        )

    mapping = store.get_mapping(provider, source_key) if store is not None else None
    source_version = payload_source_version(payload)
    if mapping is not None and source_version <= mapping.source_version:
        reason = "stale_edit" if is_edit_payload(payload) else "already_mirrored"
        return ActionResult(
            ok=True,
            code=f"{provider}.skipped",
            outputs={
                "reason": reason,
                "publication_key": source_key,
                "remote_id": mapping.remote_id,
            },
        )
    if mapping is not None and not is_edit_payload(payload):
        return ActionResult(
            ok=True,
            code=f"{provider}.skipped",
            outputs={
                "reason": "already_mirrored",
                "publication_key": source_key,
                "remote_id": mapping.remote_id,
            },
        )

    outcome = publisher([payload], mapping, is_edit_payload(payload), action, config, source_key)
    if store is not None:
        store.put_mapping(provider, source_key, outcome, source_version)
    outputs = {
        "publication_key": source_key,
        "remote_id": outcome.remote_id,
        "remote_uri": outcome.remote_uri,
        **(outcome.outputs or {}),
    }
    return ActionResult(ok=True, code=outcome.code, outputs=outputs)


def execute_flush(
    provider: str,
    action: ActionInvocation,
    config: dict[str, Any],
    publisher: PublishCallback,
) -> ActionResult:
    state_path = action.args.get("state_db_path") or config.get("state_db_path")
    if not state_path:
        return ActionResult(
            ok=True,
            code=f"{provider}.flush.complete",
            outputs={"published_count": 0, "remote_ids": []},
        )
    store = SocialMirrorStateStore(str(state_path))
    remote_ids: list[str] = []
    publication_keys: list[str] = []
    dry_run = bool(action.args.get("dry_run", config.get("dry_run", False)))
    for source_key, payloads in store.due_groups(provider, _now_epoch(action.args)):
        publication_keys.append(source_key)
        if dry_run:
            continue
        mapping = store.get_mapping(provider, source_key)
        source_version = max((payload_source_version(item) for item in payloads), default=0)
        outcome = publisher(payloads, mapping, mapping is not None, action, config, source_key)
        store.put_mapping(provider, source_key, outcome, source_version)
        store.delete_group(provider, source_key)
        remote_ids.append(outcome.remote_id)
    return ActionResult(
        ok=True,
        code=f"{provider}.flush.complete",
        outputs={
            "published_count": len(remote_ids),
            "remote_ids": remote_ids,
            "publication_keys": publication_keys,
            "dry_run": dry_run,
        },
    )


def resolve_message(update_or_message: dict[str, Any]) -> dict[str, Any]:
    for key in ("message", "edited_message", "channel_post", "edited_channel_post"):
        candidate = update_or_message.get(key)
        if isinstance(candidate, dict):
            return candidate
    return update_or_message


def extract_message_text(update_or_message: dict[str, Any]) -> str:
    message = resolve_message(update_or_message)
    value = message.get("text") or message.get("caption") or ""
    return str(value).strip()


def extract_hashtags(text: str) -> list[str]:
    return [match.group(0) for match in re.finditer(r"#[\w-]+", text, flags=re.UNICODE)]


def collect_supported_media(message: dict[str, Any]) -> list[dict[str, Any]]:
    photos = message.get("photo")
    if isinstance(photos, list) and photos:
        best = max(
            (item for item in photos if isinstance(item, dict)),
            key=lambda item: (
                int(item.get("file_size") or 0),
                int(item.get("width") or 0) * int(item.get("height") or 0),
            ),
            default=None,
        )
        if best is not None:
            return [
                {
                    "media_type": "photo",
                    "file_id": best.get("file_id"),
                    "file_unique_id": best.get("file_unique_id"),
                    "file_name": "photo.jpg",
                    "content_type": "image/jpeg",
                }
            ]
    document = message.get("document")
    if isinstance(document, dict) and str(document.get("mime_type") or "").startswith("image/"):
        return [
            {
                "media_type": "document",
                "file_id": document.get("file_id"),
                "file_unique_id": document.get("file_unique_id"),
                "file_name": document.get("file_name") or "image.bin",
                "content_type": document.get("mime_type") or "application/octet-stream",
            }
        ]
    return []


def combine_texts(payloads: list[dict[str, Any]]) -> str:
    seen: set[str] = set()
    chunks: list[str] = []
    for payload in payloads:
        text = extract_message_text(payload)
        if text and text not in seen:
            seen.add(text)
            chunks.append(text)
    return "\n\n".join(chunks).strip()


def download_telegram_media(
    payloads: list[dict[str, Any]],
    action: ActionInvocation,
    config: dict[str, Any],
) -> tuple[list[DownloadedMedia], list[str]]:
    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    for payload in payloads:
        for entry in collect_supported_media(resolve_message(payload)):
            identity = str(entry.get("file_unique_id") or entry.get("file_id") or "")
            if identity and identity not in seen:
                seen.add(identity)
                entries.append(entry)
    if not entries:
        return [], []
    gateway = build_telegram_gateway(config, action.args)
    if gateway is None:
        if bool(action.args.get("media_required", config.get("media_required", False))):
            raise ValueError("Telegram media is present but no file gateway/bot token is configured")
        return [], ["telegram_gateway_unavailable"]
    downloaded: list[DownloadedMedia] = []
    errors: list[str] = []
    try:
        for entry in entries:
            try:
                file_info = gateway.get_file(str(entry["file_id"]))
                data = gateway.download_file_bytes(str(file_info["file_path"]))
                downloaded.append(
                    DownloadedMedia(
                        media_type=str(entry.get("media_type") or "document"),
                        filename=str(entry.get("file_name") or "upload.bin"),
                        content_type=str(
                            entry.get("content_type") or "application/octet-stream"
                        ),
                        data=bytes(data),
                        file_unique_id=(
                            str(entry["file_unique_id"])
                            if entry.get("file_unique_id") is not None
                            else None
                        ),
                    )
                )
            except Exception as exc:
                if bool(action.args.get("media_required", config.get("media_required", False))):
                    raise
                errors.append(f"{type(exc).__name__}: {exc}")
    finally:
        if gateway.close is not None:
            gateway.close()
    return downloaded, errors


def build_telegram_gateway(
    config: dict[str, Any], args: dict[str, Any]
) -> TelegramFileGateway | None:
    factory = args.get("telegram_gateway_factory") or config.get("telegram_gateway_factory")
    if factory is not None:
        if isinstance(factory, str):
            factory = _load_symbol(factory)
        gateway = factory(config | args)
        close = getattr(gateway, "close", None)
        return TelegramFileGateway(
            get_file=gateway.get_file,
            download_file_bytes=gateway.download_file_bytes,
            close=close if callable(close) else None,
        )
    token = (
        args.get("telegram_bot_token")
        or config.get("telegram_bot_token")
        or os.getenv("TGCLI_BOT_TOKEN")
        or os.getenv("TELEGRAM_BOT_TOKEN")
        or os.getenv("BOT_TOKEN")
    )
    if not token:
        return None
    client_module = importlib.import_module("tg_agent_cli.api.client")
    api = client_module.TelegramBotApi(
        str(token),
        str(
            args.get("telegram_api_base")
            or config.get("telegram_api_base")
            or "https://api.telegram.org"
        ),
    )
    return TelegramFileGateway(
        get_file=api.get_file,
        download_file_bytes=api.download_file_bytes,
        close=api.close,
    )


def message_source_key(message: dict[str, Any]) -> str:
    return f"tg-message:{_message_chat_id(message)}:{message.get('message_id', 'unknown')}"


def media_group_source_key(message: dict[str, Any], media_group_id: str) -> str:
    return f"tg-media-group:{_message_chat_id(message)}:{media_group_id}"


def _message_chat_id(message: dict[str, Any]) -> Any:
    chat = message.get("chat")
    return chat.get("id", "unknown") if isinstance(chat, dict) else "unknown"


def is_edit_payload(payload: dict[str, Any]) -> bool:
    return "edited_message" in payload or "edited_channel_post" in payload


def payload_source_version(payload: dict[str, Any]) -> int:
    message = resolve_message(payload)
    timestamp = int(message.get("edit_date") or message.get("date") or 0)
    update_id = int(payload.get("update_id") or 0)
    return timestamp * 1_000_000 + (update_id % 1_000_000)


def source_created_at(payloads: list[dict[str, Any]]) -> str:
    timestamps = [
        int(resolve_message(payload).get("date") or 0)
        for payload in payloads
        if int(resolve_message(payload).get("date") or 0) > 0
    ]
    when = datetime.fromtimestamp(min(timestamps), tz=UTC) if timestamps else datetime.now(UTC)
    return when.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def deterministic_remote_key(provider: str, source_key: str, *, prefix: str = "cbtg") -> str:
    digest = hashlib.sha256(f"{provider}:{source_key}".encode()).hexdigest()[:24]
    return f"{prefix}-{digest}"


def combine_mapping_metadata(
    mapping: PublicationMapping | None, updates: dict[str, Any]
) -> dict[str, Any]:
    base = dict(mapping.metadata) if mapping is not None else {}
    base.update(updates)
    return base


def publication_payload_fingerprint(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


def _publication_attempt_from_row(row: sqlite3.Row) -> PublicationAttempt:
    return PublicationAttempt(
        provider=str(row["provider"]),
        source_key=str(row["source_key"]),
        source_version=int(row["source_version"]),
        fingerprint=str(row["fingerprint"]),
        expected_text=str(row["expected_text"]),
        previous_remote_id=(
            str(row["previous_remote_id"]) if row["previous_remote_id"] is not None else None
        ),
        remote_id=str(row["remote_id"]) if row["remote_id"] is not None else None,
        remote_uri=str(row["remote_uri"]) if row["remote_uri"] is not None else None,
        started_at=float(row["started_at"]),
    )


def _load_symbol(path: str) -> Callable[..., Any]:
    module_name, symbol = path.split(":", 1)
    loaded = getattr(importlib.import_module(module_name), symbol)
    if not callable(loaded):
        raise TypeError(f'configured gateway factory "{path}" is not callable')
    return loaded


def _now_epoch(args: dict[str, Any]) -> float:
    value = args.get("now_epoch")
    if value is None:
        return time.time()
    return float(value)
