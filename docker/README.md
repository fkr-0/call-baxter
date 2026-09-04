# Docker deployment bundle

This directory is the complete Telegram-to-WordPress example stack. It builds one Call Baxter image containing:

- `call-baxter`;
- `tg-agent-cli`;
- `cb-wordpress-plugin`;
- `cb-social-plugin` (Bluesky, Mastodon, and X publishing plugins; not required by the WordPress example flow).

Compose adds MariaDB, WordPress, and an optional Caddy webhook proxy.

## Start here

The full first-deployment guide is:

- [`TELEGRAM_WORDPRESS_TUTORIAL.md`](TELEGRAM_WORDPRESS_TUTORIAL.md)

It covers bot creation, secure env setup, WordPress installation, application-password creation, Telegram polling, webhook cutover, verification, media groups, backups, and troubleshooting.

## Deployment modes

### Polling: recommended for the first successful run

Polling needs no public domain:

```bash
cd docker
cp .env.example .env
# Edit .env: bot token, database passwords, and later the WP application password.
mkdir -p state/{run,data,caddy_data,caddy_config,mysql,wordpress}
sudo chown -R 10001:10001 state/run state/data
sudo chmod 0770 state/run state/data
docker compose up -d --build
```

The example `.env` enables `TELEGRAM_POLL_ENABLED=true`. The default Compose service set starts Call Baxter, MariaDB, and WordPress. Caddy is excluded unless its profile is requested.

Long-running schedules use renewable SQLite leases. The Telegram poller defaults to a 120-second lease renewed every 30 seconds, so a slow API call is not reclaimed merely for exceeding its initial claim.

### Webhook: public HTTPS deployment

After polling works, set `TELEGRAM_POLL_ENABLED=false`, configure the public domain and webhook secret, then run:

```bash
docker compose up -d --build call-baxter db wordpress
docker compose --profile webhook up -d caddy
```

Register the resulting HTTPS URL with Telegram as described in the tutorial.

## Service and file map

| Path/service | Purpose |
|---|---|
| `Dockerfile` | Builds the coordinated Python runtime image |
| `docker-compose.yml` | Defines Call Baxter, Caddy, MariaDB, and WordPress |
| `.env` | Deployment-specific secrets and mode selection; never commit it |
| `config/call-baxter.yml` | Plugin configuration, publication policy, polling and heartbeat schedules |
| `config/Caddyfile` | Narrow Telegram webhook and health routes |
| `rules.d/mirror-telegram-message.yml` | Mirrors new messages and stages media-group fragments |
| `rules.d/mirror-telegram-edit.yml` | Updates mapped WordPress posts after Telegram edits |
| `rules.d/flush-media-groups.yml` | Flushes due media groups on heartbeat events |
| `state/data/` | Call Baxter, Telegram projection, publication mapping, and downloaded media state |
| `state/mysql/` | MariaDB data |
| `state/wordpress/` | WordPress files and uploaded media |

## Important behavior

A single `mirror-telegram-message` rule handles both ordinary messages and Telegram media-group fragments. The WordPress plugin stages grouped fragments automatically when `media_group_wait_seconds` is greater than zero. Do not add a second broad new-message staging rule, because both rules would match and execute the mirror action.

WordPress is reachable from Call Baxter as `http://wordpress` on the private Compose network. The default host-facing setup URL is `http://localhost:8080`.

The WordPress plugin records successful media uploads in `state/data/wp-publications.db`. Its heartbeat flush reconciles old interrupted create attempts: matching deterministic posts retain their media, while proven-unattached uploads are deleted before retry. Tune the age and batch size with `WP_ORPHAN_MEDIA_CLEANUP_AFTER_SECONDS` and `WP_ORPHAN_MEDIA_CLEANUP_LIMIT`.

## Validation

From `docker/`:

```bash
docker compose config --quiet
```

From the repository root:

```bash
./scripts/verify.sh
```
