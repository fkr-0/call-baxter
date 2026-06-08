# Deployment layout

- `Dockerfile` builds one container image containing `call-baxter` and `tg-agent-cli`.
- `docker-compose.yml` runs:
  - `call-baxter` bound to `./run/cb.sock`
  - `caddy` as the public HTTPS reverse proxy
- `deploy/Caddyfile` exposes Telegram webhook traffic to the internal Unix socket.
- `deploy/call-baxter.yml` configures the runtime, Telegram plugin, projection DB path, and poll schedule.
- `.env` supplies deployment-specific values such as the Telegram bot token and webhook secret.
