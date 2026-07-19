# Home Control plugin

`call_baxter.plugins.home_control` turns normalized Telegram messages and callback
queries into a small, explicitly allowlisted home-control surface. It is intended
for a private bot that calls a narrow gateway, not for forwarding arbitrary Home
Assistant service names or shell commands.

## Configuration

```yaml
plugins:
  - module: call_baxter.plugins.telegram
    config:
      bot_token: ${TGCLI_BOT_TOKEN}
      event_source: telegram
  - module: call_baxter.plugins.home_control
    config:
      allowed_user_ids: ${HOME_CONTROL_ALLOWED_USER_IDS}
      allowed_chat_ids: ${HOME_CONTROL_ALLOWED_CHAT_IDS:-}
      gateway_url: ${HOME_CONTROL_GATEWAY_URL}
      gateway_token: ${HOME_CONTROL_GATEWAY_TOKEN}
      confirmation_db: /srv/data/home-control.db
      confirmation_ttl: ${HOME_CONTROL_CONFIRMATION_TTL:-120}
      available_scenes: ${HOME_CONTROL_AVAILABLE_SCENES:-evening,bright}
```

`gateway_url` and `gateway_token` are required, and `confirmation_ttl` must be
positive. The gateway URL must be an absolute `http://` or `https://` URL without
embedded credentials, query parameters, or fragments. A request is authorized when
either its Telegram user ID or its chat ID is allowlisted. The same authorization
check is performed again for every callback-button press.

For the shipped container deployment, use `infra/docker-compose.home-control.yml`
with `infra/.env.home-control.example`. The override activates this plugin config and
mounts `infra/rules.d/`; the base Compose file intentionally remains the minimal
runtime deployment.

## Commands and quick actions

The plugin accepts only these command forms:

```text
/status
/lights on
/lights off
/scene <configured-scene>
/restart-ha
/reboot-router
```

Normal responses and the help response carry an inline keyboard for lights on,
lights off, status, and up to four configured scenes. Button callback data is
validated against the same operation allowlist as text commands. Forged `cmd:*`
payloads cannot reach the gateway.

Scene names may contain letters, numbers, `_`, and `-`. They must also fit inside
Telegram's 64-byte `callback_data` limit after the `cmd:scene:` prefix is added.

## Destructive confirmations

`restart_ha` and `reboot_router` never execute directly. They create a confirmation
record with these properties:

- bound to the requesting Telegram user;
- expires after `confirmation_ttl` seconds;
- consumed atomically and usable only once, including across daemon processes;
- cancelled confirmations are consumed and cannot later be replayed.

Confirmation tokens use high-entropy URL-safe randomness and remain within Telegram's
callback-data limit. The SQLite store uses WAL mode, a busy timeout, and immediate
transactions for concurrent callback processing. Old consumed or expired records are
pruned when new confirmations are created.

## Telegram rule wiring

The deployment rules under `infra/rules.d/` provide the complete flow:

```text
telegram.message.new
  -> home_control.handle_message
  -> telegram.send_message with reply_markup

telegram.callback_query.new
  -> home_control.handle_callback
  -> telegram.answer_callback_query
  -> telegram.send_message with refreshed reply_markup
```

The message rule matches `from_is_bot: false`. Telegram callback updates can carry
the original bot-authored message, which is normalized as a second message event;
the filter prevents that parent message from recursively triggering Home Control.

`telegram.send_message` accepts `reply_markup` as a structured object. Exact optional
templates such as `{{ result.outputs.reply_markup }}` resolve to `null` when absent,
so rules can pass optional markup without emitting a literal unresolved template.

## Gateway contract

The plugin sends an authenticated JSON request to:

```text
POST <gateway_url>/v1/command
Authorization: Bearer <gateway_token>
Content-Type: application/json

{"operation": "lights_on"}
```

The gateway should independently enforce its own operation allowlist. A successful
response uses `{"ok": true, "message": "..."}`. Responses must be JSON objects and
are limited to 64 KiB. Network, decoding, shape, and size errors are converted into a
safe user-facing response without exposing exception details or credentials.

Gateway messages are bounded again at the Telegram boundary: chat messages are capped
at 4096 characters and callback notifications at 200 characters. The complete bounded
message is sent to the chat while the shorter notification acknowledges the button.

## Verification

Focused unit and runtime acceptance tests:

```bash
cd packages/call-baxter
uv run --extra dev python -m pytest -q \
  tests/test_home_control.py \
  tests/test_home_control_runtime.py
```

The runtime test loads the actual `infra/rules.d` files and verifies the complete
Telegram ingress → normalized event → rule → gateway action → Telegram reply path.

The release container smoke test loads the shipped Compose override, config, and rules:

```bash
./scripts/smoke-container.sh home-control
```
