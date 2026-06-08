# Architecture

## Role in the call-baxter world

This package is a **call-baxter runtime plugin**.
It is not a PHP plugin installed inside WordPress.

The intended flow is:

```text
Telegram webhook/poller -> call-baxter telegram plugin -> telegram.* events
                                     -> call-baxter rules
                                     -> wordpress.mirror_telegram_message
                                     -> wordpress.flush_due_media_groups
                                     -> WordPress REST API
```

## Main actions

`wordpress.mirror_telegram_message`
- accepts either a full Telegram update object or a single Telegram message object
- parses Telegram text/caption and supported media
- applies hashtag filtering
- derives title + slug + body HTML
- can render basic Telegram entities as HTML for the body (`bold`, `italic`, `underline`, `strikethrough`, `code`, `pre`, `url`, `text_link`)
- uploads supported media to WordPress
- creates or updates a WordPress post
- when `media_group_id` is present and staging is configured, defers publication instead of posting immediately
- can route post status and categories from hashtags
- can sync WordPress tags from hashtags

`wordpress.flush_due_media_groups`
- loads staged media-group fragments from the plugin state store
- assembles all parts for a given `chat_id + media_group_id`
- applies filters once to the combined publication text
- creates one WordPress post for the whole group
- reuses the same post on later flushes when a media-group key is already mapped

## Routing and taxonomy policy

The plugin keeps publication policy local to the WordPress side:
- `status_by_hashtag` picks a post status from matching hashtags
- `category_ids_by_hashtag` attaches configured category ids from matching hashtags
- `sync_tags_from_hashtags: true` resolves hashtags into WordPress tags through the REST API

Current tag sync behavior:
- hashtags are normalized into slugs
- existing tags are looked up by slug
- missing tags are created
- hashtags already consumed by `status_by_hashtag` are excluded from tag sync

## Responsibility split

### Telegram plugin responsibility

The **Telegram plugin** should own transport-native facts and reusable grouping semantics:
- identifying update/message kinds
- normalizing raw Telegram payloads
- recognizing `media_group_id`
- eventually, publishing higher-level aggregate events that are reusable across many sinks

This is the cleaner long-term home for media-group reassembly, because the problem is Telegram-specific rather than WordPress-specific.

### WordPress plugin responsibility

The **WordPress plugin** should own publication policy:
- title/body/slug generation
- hashtag filtering for publication
- media upload strategy
- taxonomy/status routing for WordPress posts
- post creation and update policy
- practical fallback buffering when a downstream publication target needs a whole bundle before it can post

That is why this plugin now includes a small staging/flush mechanism: it solves the immediate WordPress publishing problem without forcing the Telegram plugin to become aggregate-aware first.

## Message splits without `media_group_id`

This is a different class of problem.

If content is split across unrelated Telegram messages with no stable transport-level grouping key, the WordPress plugin should **not guess**. That belongs either in:
- an explicit authoring convention,
- a Telegram-side aggregation rule,
- or a higher-level editorial workflow.

`media_group_id` is reliable enough to buffer automatically.
Arbitrary multi-message essays are not.

## Idempotency and edits

The plugin now keeps a tiny mapping store in the same state DB used for staged media groups.

Keys:
- `tg-message:<chat_id>:<message_id>`
- `tg-media-group:<chat_id>:<media_group_id>`

Behavior:
- repeated delivery of the same Telegram message is skipped once mirrored
- `edited_message` / `edited_channel_post` updates patch the existing WordPress post
- media-group flush stores both the group key and all participating message keys


## Recommended call-baxter shape

In the call-baxter runtime, this package should be treated as a sink-side publication plugin:

- Telegram plugins emit `telegram.*` events.
- call-baxter rules decide which events should result in publication work.
- This plugin exposes WordPress-oriented actions that operate on Telegram payloads through those rules.

That keeps the WordPress side publication-focused instead of turning it into a transport adapter.
