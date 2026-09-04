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
- X uses the current `POST /2/tweets` edit contract with
  `edit_options.previous_post_id`. The compatibility default remains `edit_policy: ignore`;
  `native` opts into X's edit chain, while existing `replace` configurations retain their
  delete-then-repost semantics. Native edits create a new Post ID in the same edit chain, and a
  durable Telegram mapping advances to that newest ID.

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

For reliable duplicate suppression, configure `state_db_path`. With X, immediately before a
create/edit mutation the plugin persists an in-flight intent, then persists the returned X Post ID
before the ordinary source mapping. If the process
dies after X may have committed but before a Post ID is durable, retries perform read-only timeline
reconciliation and refuse to send another `POST /2/tweets` unless exactly one matching Post can be
proved. This can turn an ambiguous network failure into a blocked retry, but it prevents the safer
failure mode from degrading into an automatic duplicate.

Stateless X mirroring remains accepted for compatibility. It has no durable source mapping or
in-flight receipt, so it retains the narrow duplicate-create crash window and should not be the
production configuration.

Automatic X reconciliation needs credentials that can read the authenticated user and their recent
posts in addition to writing posts. If reconciliation cannot run, returns zero matches, or returns
multiple plausible matches, `XMirrorRecoveryRequired` is raised and the in-flight intent is kept for
later retry/investigation. Do not delete that intent merely to make a retry proceed: doing so
re-opens the duplicate-create window.
