# End-to-end tutorial: Telegram webhook to WordPress post

This tutorial wires the current monorepo into one flow:

```text
Telegram Bot webhook
  -> Caddy HTTPS endpoint
  -> call-baxter /v1/webhooks/telegram.update
  -> telegram plugin emits telegram.message.new / telegram.message.edited
  -> call-baxter rules invoke wordpress.mirror_telegram_message
  -> WordPress REST API creates or updates a post
```

Use this when you want Telegram messages tagged with `#blog` to create or update WordPress posts.

## What you need

- a Telegram bot token from BotFather
- a public HTTPS domain that Telegram can reach
- a WordPress site with:
  - application passwords enabled
  - a user allowed to create posts
- this repo checked out locally

## 1. Prepare the deployment env file

Start from the monorepo root:

```bash
cd infra
cp ../.env.example .env
```

Edit `.env` and set these values:

```dotenv
PUBLIC_DOMAIN=bot.example.org
ACME_EMAIL=ops@example.org

TGCLI_BOT_TOKEN=123456:replace-me
TELEGRAM_WEBHOOK_PATH=/webhooks/telegram/main
TELEGRAM_WEBHOOK_SECRET=replace-with-long-random-token

TELEGRAM_POLL_ENABLED=false
TG_MEDIA_STORAGE_MODE=file
```

Important points:

- `TELEGRAM_POLL_ENABLED=false` keeps Telegram in webhook mode instead of polling.
- `TELEGRAM_WEBHOOK_PATH` must match the public path Caddy exposes.
- `TELEGRAM_WEBHOOK_SECRET` must match the secret you register with Telegram.

## 2. Configure call-baxter with Telegram and WordPress plugins

Create or replace `infra/deploy/call-baxter.yml` with a runtime config shaped like this:

```yaml
plugins:
  - call_baxter.plugins.system
  - module: call_baxter.plugins.telegram
    config:
      bot_token: ${TGCLI_BOT_TOKEN}
      api_base: ${TELEGRAM_API_BASE:-https://api.telegram.org}
      event_source: telegram
      projection_database_url: /srv/data/tg.db
      projection_bot_ref: bot:main
      projection_source: call-baxter
      projection_media_storage_mode: ${TG_MEDIA_STORAGE_MODE:-file}
      projection_media_base_dir: /srv/data/tg-media
  - module: cb_wordpress_plugin.plugin
    config:
      base_url: https://blog.example.org
      username: wp-bot
      app_password: application-password-here
      publish_status: draft
      required_hashtag: "#blog"
      state_db_path: /srv/data/wp-publications.db
      media_group_wait_seconds: 45
      status_by_hashtag:
        "#draft": draft
        "#publish": publish
      category_ids_by_hashtag:
        "#blog": 8
      sync_tags_from_hashtags: true

rules_dir: /srv/rules.d

schedules:
  - name: heartbeat
    poller: system.heartbeat
    interval_seconds: 60
    enabled: true
    config:
      message: heartbeat
```

Why these fields matter:

- Telegram plugin:
  - receives webhook payloads
  - optionally persists Telegram projection data into `/srv/data/tg.db`
  - emits normalized `telegram.*` events
- WordPress plugin:
  - uses `base_url`, `username`, and `app_password` for the REST API
  - filters publication with `required_hashtag`
  - optionally stages media groups in `/srv/data/wp-publications.db`

## 3. Add rules that mirror Telegram messages into WordPress

Create `infra/rules.d/mirror-telegram-message.yml`:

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

Create `infra/rules.d/mirror-telegram-edit.yml`:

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

If you want media groups to be buffered and flushed as one post, also create `infra/rules.d/stage-media-group.yml`:

```yaml
id: stage-media-group
enabled: true
match:
  source: telegram
  kind: telegram.message.new
actions:
  - kind: wordpress.mirror_telegram_message
    args:
      update: "{{ event.attrs.raw_update }}"
      required_hashtag: "#blog"
      state_db_path: /srv/data/wp-publications.db
      media_group_wait_seconds: 45
```

And add `infra/rules.d/flush-media-groups.yml`:

```yaml
id: flush-media-groups
enabled: true
match:
  source: system
  kind: system.heartbeat
actions:
  - kind: wordpress.flush_due_media_groups
    args:
      state_db_path: /srv/data/wp-publications.db
```

If you only care about single-message posts first, skip the media-group rules.

## 4. Start the stack

From `infra/`:

```bash
docker compose up --build
```

The deployment layout is:

- `call-baxter` listens on `/srv/run/cb.sock`
- `caddy` is the public HTTPS endpoint
- runtime state lives under `infra/data/`

## 5. Register the Telegram webhook

After the stack is reachable on the public domain, register the bot webhook:

```bash
curl -X POST "https://api.telegram.org/bot${TGCLI_BOT_TOKEN}/setWebhook" \
  -H "Content-Type: application/json" \
  -d '{
    "url": "https://'"${PUBLIC_DOMAIN}"'/'"${TELEGRAM_WEBHOOK_PATH#/}"'",
    "secret_token": "'"${TELEGRAM_WEBHOOK_SECRET}"'"
  }'
```

Two details must line up:

- the webhook URL path must match `TELEGRAM_WEBHOOK_PATH`
- Telegram must send `X-Telegram-Bot-Api-Secret-Token`, and Caddy must validate it before forwarding

## 6. Send a test message

Send the bot a message like:

```text
#blog #publish Launch day

This came from Telegram through call-baxter.
```

Expected behavior:

- Telegram delivers the update to `https://PUBLIC_DOMAIN/TELEGRAM_WEBHOOK_PATH`
- Caddy rewrites it to `/v1/webhooks/telegram.update`
- `call-baxter` emits `telegram.message.new`
- the rule invokes `wordpress.mirror_telegram_message`
- WordPress creates a post

If you edit the Telegram message later, `mirror-telegram-edit.yml` should update the same post instead of creating another one.

## 7. Verify the flow

Useful checks:

```bash
docker compose logs -f call-baxter
docker compose logs -f caddy
```

If projection is enabled, inspect the Telegram-side database:

```bash
cd ../packages/tg-agent-cli
uv run --extra dev tg --database-url ../../infra/data/tg.db messages list
```

You should also see:

- `infra/data/cb.db` created for runtime state
- `infra/data/tg.db` created for Telegram projection state
- `infra/data/wp-publications.db` created if WordPress staging or idempotent mapping is in use

## Common failure modes

### Telegram webhook returns 403

Usually one of these:

- `TELEGRAM_WEBHOOK_SECRET` does not match the registered `secret_token`
- the request path does not match `TELEGRAM_WEBHOOK_PATH`
- Telegram is hitting an old domain or path

### No WordPress posts appear

Check:

- the Telegram message contains the required `#blog` hashtag
- `base_url`, `username`, and `app_password` are correct
- the WordPress user can create posts through the REST API

### Posts stay in draft

That is expected if:

- `publish_status: draft` is set
- the message does not contain a hashtag routed by `status_by_hashtag`, such as `#publish`

### Media groups never publish

Check:

- `state_db_path` is set consistently in both stage and flush actions
- `media_group_wait_seconds` is greater than zero
- the heartbeat schedule is enabled so `wordpress.flush_due_media_groups` runs

## Minimal first slice

If you want the shortest path to first success:

1. enable Telegram webhook ingress
2. configure the WordPress plugin
3. add only `mirror-telegram-message.yml`
4. send a plain text Telegram message with `#blog`

Once that works, add edit handling and media-group staging.
