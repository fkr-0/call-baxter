from __future__ import annotations

import importlib
from dataclasses import dataclass
import html
import os
import time
from typing import Any, Callable

from call_baxter.context import ContextFieldSpec, ContextSpec
from call_baxter.models import ActionDefinition, ActionInvocation, ActionResult
from .parser import (
    build_slug_from_text,
    build_title_from_text,
    collect_supported_media,
    combine_media,
    combine_texts,
    extract_hashtags,
    extract_media_group_id,
    extract_message_text,
    render_body_html_from_payload,
    resolve_message,
    text_to_html,
)
from .state import PublicationStateStore
from .wordpress_client import WordPressClient


@dataclass
class TelegramFileGateway:
    get_file: Callable[[str], dict[str, Any]]
    download_file_bytes: Callable[[str], bytes]


def register(registry: Any, config: dict[str, Any] | None = None) -> None:
    cfg = config or {}
    registry.add_action_type(
        _create_post_definition(), executor=lambda action, _runtime: _exec_create_post(action, cfg)
    )
    registry.add_action_type(
        _upload_media_definition(),
        executor=lambda action, _runtime: _exec_upload_media(action, cfg),
    )
    registry.add_action_type(
        _mirror_telegram_message_definition(),
        executor=lambda action, _runtime: _exec_mirror_telegram_message(action, cfg),
    )
    registry.add_action_type(
        _flush_due_media_groups_definition(),
        executor=lambda action, _runtime: _exec_flush_due_media_groups(action, cfg),
    )


def _create_post_definition() -> ActionDefinition:
    return ActionDefinition(
        kind="wordpress.create_post",
        description="Create a post in WordPress via the REST API",
        expects=ContextSpec(
            required=[
                ContextFieldSpec(name="title", type="string", description="Post title"),
                ContextFieldSpec(
                    name="content_html", type="string", description="Post HTML content"
                ),
            ],
            optional=[
                ContextFieldSpec(name="slug", type="string", description="Post slug"),
                ContextFieldSpec(name="status", type="string", description="Post status"),
                ContextFieldSpec(
                    name="featured_media_id", type="integer", description="Featured media id"
                ),
                ContextFieldSpec(name="categories", type="array", description="Category ids"),
                ContextFieldSpec(name="tags", type="array", description="Tag ids"),
            ],
        ),
    )


def _upload_media_definition() -> ActionDefinition:
    return ActionDefinition(
        kind="wordpress.upload_media",
        description="Upload a media blob to WordPress via the REST API",
        expects=ContextSpec(
            required=[
                ContextFieldSpec(name="filename", type="string", description="Target filename"),
                ContextFieldSpec(name="content_type", type="string", description="Mime type"),
                ContextFieldSpec(
                    name="data", type="string", description="Binary bytes encoded as latin-1 string"
                ),
            ],
            optional=[],
        ),
    )


def _mirror_telegram_message_definition() -> ActionDefinition:
    return ActionDefinition(
        kind="wordpress.mirror_telegram_message",
        description="Parse a Telegram update/message and create or update a WordPress post, optionally staging media groups first",
        expects=ContextSpec(
            required=[],
            optional=[
                ContextFieldSpec(
                    name="update", type="object", description="Telegram update object"
                ),
                ContextFieldSpec(
                    name="message", type="object", description="Telegram message object"
                ),
                ContextFieldSpec(
                    name="required_hashtag", type="string", description="Required hashtag"
                ),
                ContextFieldSpec(
                    name="state_db_path",
                    type="string",
                    description="State db path for staged media groups and mappings",
                ),
                ContextFieldSpec(
                    name="media_group_wait_seconds",
                    type="integer",
                    description="How long to buffer a media group before flushing",
                ),
                ContextFieldSpec(
                    name="now_epoch",
                    type="number",
                    description="Current time override for deterministic scheduling",
                ),
            ],
        ),
    )


def _flush_due_media_groups_definition() -> ActionDefinition:
    return ActionDefinition(
        kind="wordpress.flush_due_media_groups",
        description="Flush staged Telegram media groups that have reached their due time and publish one WordPress post per group",
        expects=ContextSpec(
            required=[],
            optional=[
                ContextFieldSpec(
                    name="state_db_path",
                    type="string",
                    description="State db path for staged media groups",
                ),
                ContextFieldSpec(
                    name="now_epoch",
                    type="number",
                    description="Current time override for deterministic scheduling",
                ),
            ],
        ),
    )


def _exec_create_post(action: ActionInvocation, config: dict[str, Any]) -> ActionResult:
    client = _build_client(config, action.args)
    post = client.create_post(
        title=str(action.args["title"]),
        content_html=str(action.args["content_html"]),
        slug=action.args.get("slug"),
        status=str(action.args.get("status") or config.get("publish_status", "draft")),
        featured_media_id=action.args.get("featured_media_id"),
        categories=_to_int_list(action.args.get("categories")),
        tags=_to_int_list(action.args.get("tags")),
        author_id=_optional_int(action.args.get("author_id") or config.get("default_author")),
        post_type=str(action.args.get("post_type") or config.get("post_type") or "post"),
    )
    return ActionResult(
        ok=True,
        code="wordpress.post.created",
        outputs={"post_id": post.id, "link": str(post.link) if post.link else None},
    )


def _exec_upload_media(action: ActionInvocation, config: dict[str, Any]) -> ActionResult:
    client = _build_client(config, action.args)
    raw = action.args["data"]
    data = raw.encode("latin-1") if isinstance(raw, str) else bytes(raw)
    media = client.upload_media(
        filename=str(action.args["filename"]),
        content_type=str(action.args["content_type"]),
        data=data,
    )
    return ActionResult(
        ok=True,
        code="wordpress.media.uploaded",
        outputs={
            "media_id": media.id,
            "source_url": str(media.source_url) if media.source_url else None,
        },
    )


def _exec_mirror_telegram_message(action: ActionInvocation, config: dict[str, Any]) -> ActionResult:
    payload = action.args.get("update") or action.args.get("message") or {}
    message = resolve_message(payload)
    text = extract_message_text(payload)
    media_entries = collect_supported_media(message)
    if not text.strip() and not media_entries:
        return ActionResult(ok=True, code="wordpress.skipped", outputs={"reason": "empty_message"})

    state_path = action.args.get("state_db_path") or config.get("state_db_path")
    store = PublicationStateStore(str(state_path)) if state_path else None
    now_epoch = _now_epoch(action.args)
    media_group_wait_seconds = float(
        action.args.get("media_group_wait_seconds") or config.get("media_group_wait_seconds") or 0
    )
    media_group_id = extract_media_group_id(payload)
    publication_key = _publication_key(message, media_group_id) if media_group_id else None
    message_key = _message_key(message)

    if publication_key and store and media_group_wait_seconds > 0:
        filter_result = _apply_filters(
            text,
            action.args,
            config,
            payload=payload,
            include_content_filters=False,
        )
        if filter_result is not None:
            return filter_result
        state = store.stage_payload(
            publication_key,
            payload,
            due_at=now_epoch + media_group_wait_seconds,
        )
        return ActionResult(
            ok=True,
            code="wordpress.deferred",
            outputs={
                "publication_key": publication_key,
                "part_count": len(state["parts"]),
                "due_at": state["due_at"],
                "media_group_id": media_group_id,
            },
        )

    filter_result = _apply_filters(text, action.args, config, payload=payload)
    if filter_result is not None:
        return filter_result

    if bool(action.args.get("dry_run", config.get("dry_run", False))):
        hashtags = extract_hashtags(text) if text else []
        return ActionResult(
            ok=True,
            code="wordpress.dry_run",
            outputs={
                "title": build_title_from_text(text),
                "slug": build_slug_from_text(text),
                "hashtags": hashtags,
                "media_count": len(media_entries),
                "post_type": str(action.args.get("post_type") or config.get("post_type") or "post"),
                "status": _resolve_status(hashtags, action.args, config),
            },
        )

    existing_post_id = None
    if store is not None:
        existing_post_id = store.get_mapping(message_key)
        if existing_post_id is None and publication_key is not None:
            existing_post_id = store.get_mapping(publication_key)

    is_edit = _is_edit_payload(payload)
    if existing_post_id is not None and not is_edit:
        return ActionResult(
            ok=True,
            code="wordpress.skipped",
            outputs={
                "reason": "already_mirrored",
                "post_id": existing_post_id,
                "mapping_key": publication_key or message_key,
            },
        )

    publish_result, publish_code = _publish_payloads(
        [payload], action.args, config, existing_post_id=existing_post_id
    )
    if store is not None:
        _store_mappings(
            store,
            [payload],
            publish_result["post_id"],
            publication_key_override=publication_key,
            now_epoch=now_epoch,
        )
    return ActionResult(ok=True, code=publish_code, outputs=publish_result)


def _exec_flush_due_media_groups(action: ActionInvocation, config: dict[str, Any]) -> ActionResult:
    state_path = action.args.get("state_db_path") or config.get("state_db_path")
    if not state_path:
        return ActionResult(
            ok=True, code="wordpress.flush.complete", outputs={"created_count": 0, "post_ids": []}
        )
    store = PublicationStateStore(str(state_path))
    now_epoch = _now_epoch(action.args)
    post_ids: list[int] = []
    publication_keys: list[str] = []
    updated_post_ids: list[int] = []
    dry_run_count = 0
    with store.connection():
        for entry in store.due_entries(now_epoch):
            combined_text = combine_texts(entry["parts"])
            first_payload = entry["parts"][0] if entry["parts"] else {}
            filter_result = _apply_filters(
                combined_text,
                action.args,
                config,
                payload=first_payload,
            )
            publication_key = str(entry["publication_key"])
            existing_post_id = store.get_mapping(publication_key)
            if filter_result is None and bool(
                action.args.get("dry_run", config.get("dry_run", False))
            ):
                dry_run_count += 1
                publication_keys.append(publication_key)
            elif filter_result is None:
                result, code = _publish_payloads(
                    entry["parts"], action.args, config, existing_post_id=existing_post_id
                )
                if code == "wordpress.post.updated":
                    updated_post_ids.append(int(result["post_id"]))
                else:
                    post_ids.append(int(result["post_id"]))
                publication_keys.append(publication_key)
                _store_mappings(
                    store,
                    entry["parts"],
                    int(result["post_id"]),
                    publication_key_override=publication_key,
                    now_epoch=now_epoch,
                )
            else:
                publication_keys.append(publication_key)
            store.delete(publication_key)
    return ActionResult(
        ok=True,
        code="wordpress.flush.complete",
        outputs={
            "created_count": len(post_ids),
            "updated_count": len(updated_post_ids),
            "dry_run_count": dry_run_count,
            "post_ids": post_ids,
            "updated_post_ids": updated_post_ids,
            "publication_keys": publication_keys,
        },
    )


def _apply_filters(
    text: str,
    args: dict[str, Any],
    config: dict[str, Any],
    *,
    payload: dict[str, Any] | None = None,
    include_content_filters: bool = True,
) -> ActionResult | None:
    payload = payload or {}
    resolved_message = resolve_message(payload) if payload else {}
    message = resolved_message if isinstance(resolved_message, dict) else {}
    chat_value = message.get("chat")
    chat = chat_value if isinstance(chat_value, dict) else {}
    chat_id = chat.get("id")
    chat_username = chat.get("username")

    allowed_chat_ids = args.get("allowed_chat_ids") or config.get("allowed_chat_ids")
    if allowed_chat_ids and chat_id not in {int(item) for item in allowed_chat_ids}:
        return ActionResult(
            ok=True,
            code="wordpress.skipped",
            outputs={"reason": "chat_not_allowed"},
        )

    allowed_channel_usernames = args.get("allowed_channel_usernames") or config.get(
        "allowed_channel_usernames"
    )
    if allowed_channel_usernames:
        normalized = {str(item).lstrip("@").casefold() for item in allowed_channel_usernames}
        if not chat_username or str(chat_username).lstrip("@").casefold() not in normalized:
            return ActionResult(
                ok=True,
                code="wordpress.skipped",
                outputs={"reason": "channel_not_allowed"},
            )

    require_channel_post = bool(
        args.get("require_channel_post", config.get("require_channel_post", False))
    )
    if require_channel_post and not ("channel_post" in payload or "edited_channel_post" in payload):
        return ActionResult(
            ok=True,
            code="wordpress.skipped",
            outputs={"reason": "channel_post_required"},
        )

    if not include_content_filters:
        return None

    hashtags = extract_hashtags(text) if text else []
    required_hashtag = args.get("required_hashtag") or config.get("required_hashtag")
    if required_hashtag and required_hashtag not in hashtags:
        return ActionResult(
            ok=True,
            code="wordpress.skipped",
            outputs={"reason": "required_hashtag_missing"},
        )
    allowlist = args.get("hashtag_allowlist") or config.get("hashtag_allowlist")
    if allowlist and not any(tag in hashtags for tag in allowlist):
        return ActionResult(
            ok=True,
            code="wordpress.skipped",
            outputs={"reason": "allowlist_missing"},
        )
    blocklist = args.get("hashtag_blocklist") or config.get("hashtag_blocklist")
    if blocklist and any(tag in hashtags for tag in blocklist):
        return ActionResult(
            ok=True,
            code="wordpress.skipped",
            outputs={"reason": "blocklist_hit"},
        )
    return None


def _publish_payloads(
    payloads: list[dict[str, Any]],
    args: dict[str, Any],
    config: dict[str, Any],
    *,
    existing_post_id: int | None = None,
) -> tuple[dict[str, Any], str]:
    combined_text = combine_texts(payloads)
    hashtags = extract_hashtags(combined_text) if combined_text else []
    title = build_title_from_text(combined_text)
    slug = build_slug_from_text(combined_text)
    content_html = _build_content_html(payloads, combined_text)
    media_entries = combine_media(payloads)

    client = _build_client(config, args)
    featured_media_id: int | None = None
    featured_gallery_index: int | None = None
    uploaded_media: list[dict[str, str]] = []
    media_errors: list[dict[str, str]] = []
    use_featured_media = bool(
        args.get("use_featured_media", config.get("use_featured_media", True))
    )
    media_retry_attempts = max(
        1,
        int(args.get("media_retry_attempts") or config.get("media_retry_attempts") or 1),
    )
    retry_backoff_seconds = max(
        0.0,
        float(
            args.get("media_retry_backoff_seconds")
            or config.get("media_retry_backoff_seconds")
            or 0.0
        ),
    )
    if media_entries:
        gateway = _build_gateway(config, args)
        for media in media_entries:
            if gateway is None or not media.get("file_id"):
                continue
            uploaded = None
            last_error: Exception | None = None
            for attempt in range(media_retry_attempts):
                try:
                    file_info = gateway.get_file(str(media["file_id"]))
                    file_path = str(file_info["file_path"])
                    media_bytes = gateway.download_file_bytes(file_path)
                    uploaded = client.upload_media(
                        filename=str(media.get("file_name") or media["file_id"]),
                        content_type=str(media.get("content_type") or "application/octet-stream"),
                        data=media_bytes,
                    )
                    break
                except Exception as exc:
                    last_error = exc
                    if attempt + 1 < media_retry_attempts and retry_backoff_seconds > 0:
                        time.sleep(retry_backoff_seconds)
            if uploaded is None:
                media_errors.append(
                    {
                        "file_id": str(media.get("file_id") or ""),
                        "media_type": str(media.get("media_type") or ""),
                        "error": str(last_error or "media upload failed"),
                    }
                )
                continue
            media_type = str(media.get("media_type") or "")
            content_type = str(media.get("content_type") or "")
            if (
                use_featured_media
                and featured_media_id is None
                and _is_image_media(media_type, content_type)
            ):
                featured_media_id = uploaded.id
                featured_gallery_index = len(uploaded_media)
            if uploaded.source_url:
                uploaded_media.append(
                    {
                        "url": str(uploaded.source_url),
                        "media_type": media_type,
                        "content_type": content_type,
                    }
                )
    gallery_markup = _render_gallery_markup(
        uploaded_media, featured_gallery_index=featured_gallery_index
    )
    content_html = (
        f"{content_html}{gallery_markup}" if gallery_markup else (content_html or "<p></p>")
    )
    status = _resolve_status(hashtags, args, config)
    categories = _resolve_category_ids(hashtags, args, config)
    tags = _resolve_tag_ids(client, hashtags, args, config)
    author_id = _optional_int(args.get("author_id") or config.get("default_author"))
    post_type = str(args.get("post_type") or config.get("post_type") or "post")
    if existing_post_id is not None:
        post = client.update_post(
            post_id=int(existing_post_id),
            title=title,
            content_html=content_html,
            slug=slug,
            status=status,
            featured_media_id=featured_media_id,
            categories=categories,
            tags=tags,
            author_id=author_id,
            post_type=post_type,
        )
        code = "wordpress.post.updated"
    else:
        post = client.create_post(
            title=title,
            content_html=content_html,
            slug=slug,
            status=status,
            featured_media_id=featured_media_id,
            categories=categories,
            tags=tags,
            author_id=author_id,
            post_type=post_type,
        )
        code = "wordpress.post.created"
    return {
        "post_id": post.id,
        "link": str(post.link) if post.link else None,
        "slug": slug,
        "featured_media_id": featured_media_id,
        "hashtags": hashtags,
        "categories": categories,
        "tags": tags,
        "status": status,
        "media_errors": media_errors,
    }, code


def _build_content_html(payloads: list[dict[str, Any]], combined_text: str) -> str:
    if len(payloads) == 1:
        return render_body_html_from_payload(payloads[0])
    body_html_parts = [
        render_body_html_from_payload(payload)
        for payload in payloads
        if extract_message_text(payload).strip()
    ]
    body_html_parts = [part for part in body_html_parts if part != "<p></p>"]
    if body_html_parts:
        return "".join(body_html_parts)
    return text_to_html(combined_text) if combined_text.strip() else "<p></p>"


def _resolve_status(hashtags: list[str], args: dict[str, Any], config: dict[str, Any]) -> str:
    route = dict(config.get("status_by_hashtag") or {})
    route.update(args.get("status_by_hashtag") or {})
    for hashtag in hashtags:
        if hashtag in route:
            return str(route[hashtag])
    return str(args.get("status") or config.get("publish_status", "draft"))


def _resolve_category_ids(
    hashtags: list[str], args: dict[str, Any], config: dict[str, Any]
) -> list[int] | None:
    explicit = _to_int_list(args.get("categories"))
    if explicit is not None:
        return explicit
    route = dict(config.get("category_ids_by_hashtag") or {})
    route.update(args.get("category_ids_by_hashtag") or {})
    categories: list[int] = []
    for hashtag in hashtags:
        if hashtag in route:
            categories.append(int(route[hashtag]))
    if categories:
        return categories
    return _to_int_list(config.get("categories"))


def _resolve_tag_ids(
    client: WordPressClient, hashtags: list[str], args: dict[str, Any], config: dict[str, Any]
) -> list[int] | None:
    explicit = _to_int_list(args.get("tags"))
    if explicit is not None:
        return explicit
    configured = _to_int_list(config.get("tags"))
    if configured is not None:
        return configured
    sync_enabled = bool(
        args.get("sync_tags_from_hashtags", config.get("sync_tags_from_hashtags", False))
    )
    if not sync_enabled:
        return None
    status_route = dict(config.get("status_by_hashtag") or {})
    status_route.update(args.get("status_by_hashtag") or {})
    hashtags_to_sync = [tag for tag in hashtags if tag not in status_route]
    tag_ids: list[int] = []
    for hashtag in hashtags_to_sync:
        name = hashtag[1:]
        slug = build_slug_from_text(name, max_length=60)
        existing = client.list_tags_by_slug(slug)
        if existing:
            tag_ids.append(int(existing[0].id))
            continue
        created = client.create_tag(name=name, slug=slug)
        tag_ids.append(int(created.id))
    return tag_ids or None


def _to_int_list(value: Any) -> list[int] | None:
    if value is None:
        return None
    if isinstance(value, (list, tuple)):
        return [int(item) for item in value]
    return [int(value)]


def _optional_int(value: Any) -> int | None:
    if value in (None, ""):
        return None
    return int(value)


def _build_client(config: dict[str, Any], args: dict[str, Any]) -> WordPressClient:
    base_url = args.get("base_url") or config.get("base_url")
    username = args.get("username") or config.get("username")
    app_password = args.get("app_password") or config.get("app_password")
    if not base_url:
        raise ValueError("WordPress 'base_url' must be provided in args or plugin config")
    if not username:
        raise ValueError("WordPress 'username' must be provided in args or plugin config")
    if not app_password:
        raise ValueError("WordPress 'app_password' must be provided in args or plugin config")
    transport = args.get("http_transport") or config.get("http_transport")
    return WordPressClient(
        base_url=str(base_url),
        username=str(username),
        app_password=str(app_password),
        transport=transport,
    )


def _build_gateway(config: dict[str, Any], args: dict[str, Any]) -> TelegramFileGateway | None:
    factory = args.get("telegram_gateway_factory") or config.get("telegram_gateway_factory")
    if factory is not None:
        if isinstance(factory, str):
            factory = _load_symbol(factory)
        gateway = factory(config | args)
        return TelegramFileGateway(
            get_file=gateway.get_file,
            download_file_bytes=gateway.download_file_bytes,
        )

    bot_token = (
        args.get("telegram_bot_token")
        or config.get("telegram_bot_token")
        or args.get("bot_token")
        or config.get("bot_token")
        or os.getenv("TGCLI_BOT_TOKEN")
        or os.getenv("TELEGRAM_BOT_TOKEN")
        or os.getenv("BOT_TOKEN")
    )
    if not bot_token:
        return None
    client_module = importlib.import_module("tg_agent_cli.api.client")
    telegram_bot_api = client_module.TelegramBotApi
    api = telegram_bot_api(
        str(bot_token),
        str(
            args.get("telegram_api_base")
            or config.get("telegram_api_base")
            or "https://api.telegram.org"
        ),
    )
    return TelegramFileGateway(
        get_file=api.get_file,
        download_file_bytes=api.download_file_bytes,
    )


def _publication_key(message: dict[str, Any], media_group_id: str) -> str:
    chat = message.get("chat", {})
    return f"tg-media-group:{chat.get('id', 'unknown')}:{media_group_id}"


def _message_key(message: dict[str, Any]) -> str:
    chat = message.get("chat", {})
    return f"tg-message:{chat.get('id', 'unknown')}:{message.get('message_id', 'unknown')}"


def _is_edit_payload(payload: dict[str, Any]) -> bool:
    return "edited_message" in payload or "edited_channel_post" in payload


def _store_mappings(
    store: PublicationStateStore,
    payloads: list[dict[str, Any]],
    wp_post_id: int,
    *,
    publication_key_override: str | None,
    now_epoch: float,
) -> None:
    if publication_key_override is not None:
        store.put_mapping(publication_key_override, int(wp_post_id), now_epoch)
    for payload in payloads:
        store.put_mapping(_message_key(resolve_message(payload)), int(wp_post_id), now_epoch)


def _now_epoch(args: dict[str, Any]) -> float:
    value = args.get("now_epoch")
    if value is None:
        return time.time()
    return float(value)


def _load_symbol(path: str) -> Callable[..., Any]:
    module_name, symbol = path.split(":", 1)
    mod = importlib.import_module(module_name)
    loaded = getattr(mod, symbol)
    if not callable(loaded):
        raise TypeError(f'telegram_gateway_factory "{path}" is not callable')
    return loaded


def _is_image_media(media_type: str, content_type: str) -> bool:
    if media_type == "photo":
        return True
    if media_type == "document" and content_type.startswith("image/"):
        return True
    return content_type.startswith("image/")


def _render_gallery_markup(
    uploaded_media: list[dict[str, str]], *, featured_gallery_index: int | None
) -> str:
    if not uploaded_media:
        return ""
    figures: list[str] = []
    for idx, item in enumerate(uploaded_media):
        if featured_gallery_index is not None and idx == featured_gallery_index:
            continue
        url = html.escape(str(item["url"]), quote=True)
        media_type = str(item.get("media_type") or "")
        content_type = str(item.get("content_type") or "")
        if media_type in {"video", "animation"} or content_type.startswith("video/"):
            figures.append(
                f'<figure><video controls preload="metadata" src="{url}"></video></figure>'
            )
        else:
            figures.append(f'<figure><img src="{url}" alt="" /></figure>')
    return "".join(figures)
