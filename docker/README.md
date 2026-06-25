# Docker deployment bundle

This directory provides a self-contained Docker deployment layout for the Telegram webhook to WordPress flow.

Contents:

- `Dockerfile`: builds one image containing `call-baxter`, `tg-agent-cli`, and `cb-wordpress-plugin`
- `docker-compose.yml`: runs `call-baxter`, `caddy`, `mariadb`, and `wordpress`
- `.env.example`: env-file driven runtime configuration
- `config/`: runtime and Caddy configuration mounted read-only into containers
- `rules.d/`: example Telegram-to-WordPress rules
- `state/`: bind-mount target for runtime and WordPress state

## Quick start

```bash
cd docker
cp .env.example .env
mkdir -p state/run state/data state/caddy_data state/caddy_config state/mysql state/wordpress
docker compose up --build
```

The main editable surfaces are:

- `.env`
- `config/call-baxter.yml`
- `config/Caddyfile`
- `rules.d/*.yml`

## What this stack includes

- Telegram ingress through `caddy`
- `call-baxter` runtime over a Unix socket
- optional Telegram projection storage in `state/data/tg.db`
- WordPress publication staging/idempotency storage in `state/data/wp-publications.db`
- local WordPress + MariaDB for end-to-end testing

## Notes

- Telegram still requires a public HTTPS URL. For local-only testing, expose `caddy` through a tunnel or public host.
- `WP_APP_PASSWORD` must be updated after the WordPress user and application password are created.
- The compose file is env-file driven; keep secrets in `docker/.env`, not in the tracked config files.
