# cb-social-plugin

Call Baxter publishing plugins for Bluesky, Mastodon, and X. Each provider exposes its own
native post/media actions plus a Telegram-oriented mirror action matching the operational shape
of `wordpress.mirror_telegram_message`.

## Mirror actions

- `bluesky.mirror_telegram_message`
- `mastodon.mirror_telegram_message`
- `x.mirror_telegram_message`

All three accept either `update` or `message`, support `required_hashtag`, `dry_run`, durable
`state_db_path` mappings, Telegram image download through the same bot/factory gateway convention
as the WordPress plugin, and optional `media_group_wait_seconds` staging with the corresponding
`<provider>.flush_due_media_groups` action.

Provider semantics deliberately follow the remote APIs instead of pretending they are identical:

- Bluesky mirrors use a deterministic AT Protocol record key and `putRecord`, so an existing
  Telegram source can be upserted in place. URL facets are emitted with UTF-8 byte offsets.
- Mastodon mirrors use status create/edit endpoints; creates receive a deterministic
  `Idempotency-Key` and Telegram edits patch the mapped status.
- X uses the v2 create endpoint's `edit_options.previous_post_id` contract for native edits.
  `edit_policy: native` is the default; `ignore` and explicit non-atomic `replace` remain available.

The first media slice is intentionally image-only. Video/GIF processing is not silently emulated:
unsupported media is reported in `media_errors` unless `media_required: true`, in which case the
mirror fails closed.

## Example rule

```yaml
id: telegram-to-bluesky
enabled: true
match:
  source: telegram
  kind: telegram.message.new
actions:
  - kind: bluesky.mirror_telegram_message
    args:
      update: "{{ event.attrs.raw_update }}"
      required_hashtag: "#social"
```

For reliable duplicate suppression, configure `state_db_path` for Mastodon and X mirrors. Bluesky
also benefits from the local mapping for source-version checks and edit metadata even though its
deterministic record key gives the remote write a stable target.
