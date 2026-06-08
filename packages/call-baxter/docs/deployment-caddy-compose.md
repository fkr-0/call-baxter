# call-baxter deployment with Caddy and Docker Compose

## Goal

Keep `call-baxter` off the public TCP surface and expose only a narrow HTTPS webhook path through Caddy.

## Runtime layout

```text
Telegram
  -> https://PUBLIC_DOMAIN${TELEGRAM_WEBHOOK_PATH}
  -> Caddy
  -> unix:///srv/run/cb.sock
  -> call-baxter daemon
  -> telegram plugin persistence + event emission
  -> tg-agent-cli projection db at /srv/data/tg.db
```

## Bound host paths

```text
./run/cb.sock
./data/cb.db
./data/tg.db
./rules.d/
./caddy_data/
./caddy_config/
```

## Why this split

- Telegram requires an HTTPS webhook URL on supported ports only. citeturn148104view1
- Caddy can reverse proxy to a Unix socket using `unix//path.sock`. citeturn361875view1
- Docker Compose uses the project `.env` file for interpolation, which is why the deployment scaffold keeps the public domain, bot token, and webhook secret in `.env`. citeturn148104view2

## Operational notes

- `call-baxter` binds HTTP to `./run/cb.sock`.
- Caddy is the only container publishing ports 80 and 443.
- The Telegram secret token is checked at the proxy edge before the request is forwarded.
- Polling stays inside `call-baxter`; webhook and polling both sink the same Telegram plugin normalization path.
