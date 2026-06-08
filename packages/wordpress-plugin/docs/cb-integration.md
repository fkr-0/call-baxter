# call-baxter integration

This package is meant to live on the call-baxter side of the boundary.

- `call-baxter` receives and routes Telegram events.
- Telegram-specific source plugins emit `telegram.*` events.
- call-baxter rules choose when WordPress actions fire.
- This plugin does **not** fetch Telegram updates itself.

## Recommended rule shapes

### Mirror a normal Telegram message

```yaml
id: mirror-telegram-message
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

### Update a post when Telegram edits the message

```yaml
id: mirror-telegram-edit
enabled: true
match:
  source: telegram
  kind: telegram.message.edited
actions:
  - kind: wordpress.mirror_telegram_message
    args:
      update: "{{ event.attrs.raw_update }}"
      required_hashtag: "#blog"
```

### Stage media-group fragments

```yaml
id: stage-telegram-media-group
enabled: true
match:
  source: telegram
  kind: telegram.message.new
actions:
  - kind: wordpress.mirror_telegram_message
    args:
      update: "{{ event.attrs.raw_update }}"
      required_hashtag: "#blog"
      state_db_path: ./state/wp-publications.db
      media_group_wait_seconds: 45
```

### Flush due media groups from a call-baxter scheduler

```yaml
id: flush-telegram-media-groups
enabled: true
match:
  source: system
  kind: system.heartbeat
actions:
  - kind: wordpress.flush_due_media_groups
    args:
      state_db_path: ./state/wp-publications.db
```

## Responsibility split

The practical split is:

- Telegram plugin responsibility
  - webhook / polling transport
  - Telegram-native event detection
  - stable `telegram.*` events
  - optionally aggregate native transport concepts like `media_group_id`

- WordPress plugin responsibility
  - publication policy
  - title / slug / body extraction
  - hashtag routing
  - taxonomy syncing
  - WordPress media / post creation
  - temporary staging when publication needs to wait for a grouped bundle

### Where should media-group reassembly live?

Long term, transport-native grouping belongs most cleanly in the Telegram plugin.
That keeps the grouping reusable for non-WordPress sinks too.

But in the current architecture, the WordPress plugin still owns a valid **publication-side** staging layer:

- Telegram emits one event per update.
- call-baxter rules route those events.
- WordPress plugin stages by `chat_id + media_group_id` when it needs the whole bundle before publication.

That is a sane short-to-medium-term split because the staging is narrowly tied to publication timing rather than Telegram transport itself.

### What should *not* live here?

Arbitrary multi-message editorial reconstruction without a stable key should not be guessed here.
If a publication spans several unrelated Telegram messages with no `media_group_id`, that should be solved upstream:

- explicit Telegram-side aggregation
- authoring convention
- or editorial tooling
