# Minimal Call Baxter deployment layout

This directory supports the small runtime-only Compose stack in `infra/`.

It contains:

- `Dockerfile`: installs `call-baxter` and `tg-agent-cli`;
- `docker-compose.yml`: runs Call Baxter and Caddy;
- `deploy/Caddyfile`: exposes a narrow Telegram webhook path to the internal Unix socket;
- `deploy/call-baxter.yml`: configures the Telegram plugin, projection database, and optional polling schedule;
- `deploy/home-control.yml`: configures the allowlisted Home Control plugin, Telegram polling, and confirmation storage;
- `.env`: supplies the bot token, public domain, webhook secret, and polling settings.

## Scope boundary

This stack does **not** install `cb-wordpress-plugin` and does **not** run WordPress or MariaDB.

Use it when:

- Call Baxter has no WordPress sink;
- WordPress runs elsewhere and you will install/configure the plugin separately;
- you only need Telegram ingestion, projection storage, rules, and Caddy webhook ingress.

For the complete bundled Telegram-to-WordPress example, use:

```text
docker/TELEGRAM_WORDPRESS_TUTORIAL.md
```

## Start the minimal stack

From the repository root:

```bash
cd infra
cp .env.example .env
# Edit .env before starting.
mkdir -p run data caddy_data caddy_config
sudo chown -R 10001:10001 run data caddy_data caddy_config
docker compose config --quiet
docker compose up -d --build
```

The runtime binds to `./run/cb.sock`; Caddy is the only service publishing ports `80` and `443`.

## Home Control deployment

Use `deploy/home-control.yml` when the bot should expose the narrow `/status`,
lights, configured-scene, restart, and router-reboot command set. Configure:

```text
HOME_CONTROL_ALLOWED_USER_IDS
HOME_CONTROL_ALLOWED_CHAT_IDS
HOME_CONTROL_GATEWAY_URL
HOME_CONTROL_GATEWAY_TOKEN
HOME_CONTROL_AVAILABLE_SCENES
```

Start the shipped Home Control configuration with the dedicated Compose override:

```bash
cd infra
cp .env.home-control.example .env
# Replace every placeholder, then choose polling or configure the webhook.
docker compose \
  -f docker-compose.yml \
  -f docker-compose.home-control.yml \
  config --quiet
docker compose \
  -f docker-compose.yml \
  -f docker-compose.home-control.yml \
  up -d --build
```

The override replaces the default runtime configuration and root example rules with
`deploy/home-control.yml` and `infra/rules.d/`. Running the base Compose file alone
does not enable Home Control.

The accompanying `infra/rules.d/home-control-*.yml` rules return Telegram inline
keyboards and revalidate authorization on callback presses. Destructive operations
remain user-bound, expiring, single-use confirmations.

## Build the Home Control image

Docker Routes consumes a local image named `call-baxter:home-control`. Build it
from this checkout before applying the Home Control VPS role:

```bash
TELEGRAM_APP_KIT_SOURCE=/home/user/code/telegram-app-kit \
  ./scripts/build-home-control-image.sh
```

The image carries the capability label
`dev.fkr.call-baxter.capability.telegram-edit-message=1` and the derived-image
label `dev.fkr.call-baxter.capability.telegram-miniapp-runtime=1`. The build
creates exactly one wheel from the reviewed `telegram-app-kit` checkout,
installs that wheel without a source `PYTHONPATH`, and records its package
version and SHA-256 as image labels. Docker Routes checks those labels before
changing the deployed Home Control runtime, so an older or differently built
image cannot be combined with the persistent Mini App sidecar.
