# cb-wordpress-plugin

A call-baxter WordPress bridge plugin for rules that act on Telegram events.

Main actions:
- `wordpress.mirror_telegram_message`
- `wordpress.flush_due_media_groups`

Lower-level actions:
- `wordpress.create_post`
- `wordpress.upload_media`

The plugin is designed for rules like:

```yaml
id: mirror-telegram-message-to-wordpress
enabled: true
match:
  source: telegram
  kind: telegram.message.new
actions:
  - kind: wordpress.mirror_telegram_message
    args:
      update: "{{ event.attrs.raw_update }}"
      required_hashtag: "#blog"
```

For Telegram media groups, the practical first slice is:
- stage each fragment with `wordpress.mirror_telegram_message`
- let the plugin buffer by `chat_id + media_group_id`
- flush due groups with `wordpress.flush_due_media_groups`
- create exactly one WordPress post from the assembled bundle

See `docs/architecture.md` and `docs/cb-integration.md` for call-baxter rule/action shape and the responsibility split between the Telegram plugin and the WordPress plugin.

New in this build:
- idempotent mapping store keyed by Telegram message ref and media-group key
- duplicate deliveries are skipped once already mirrored
- Telegram edits update the existing WordPress post instead of creating a new one
- hashtag-based post status routing (`status_by_hashtag`)
- hashtag-based category routing (`category_ids_by_hashtag`)
- WordPress tag syncing from hashtags (`sync_tags_from_hashtags`)
- richer Telegram entity-aware HTML rendering for the mirrored body

## Loading in call-baxter

Explicit module loading:

```yaml
plugins:
  - module: cb_wordpress_plugin.plugin
    config:
      base_url: https://example.com
      username: wp-bot
      app_password: application-password-here
```

Entry-point discovery (after installing this package into the same environment as `call-baxter`):

```yaml
discover_entry_points: true
entry_point_groups:
  - call_baxter.plugins
plugins:
  - call_baxter.plugins.system
  - call_baxter.plugins.telegram
```

When discovery is enabled, this package contributes the `wordpress` entry in `call_baxter.plugins`.
