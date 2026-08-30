#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

docker compose --env-file "${ROOT}/docker/.env.example" -f "${ROOT}/docker/docker-compose.yml" config >/dev/null
grep -Eq '^USER[[:space:]]+call-baxter$' "${ROOT}/docker/Dockerfile"
grep -Eq '^HEALTHCHECK[[:space:]]+' "${ROOT}/docker/Dockerfile"
grep -Eq '/opt/baxter/wordpress-plugin' "${ROOT}/docker/Dockerfile"
grep -Eq '^[[:space:]]+user:[[:space:]]+"?10001:10001"?$' "${ROOT}/docker/docker-compose.yml"
grep -Eq '^[[:space:]]+read_only:[[:space:]]+true$' "${ROOT}/docker/docker-compose.yml"
grep -Eq '^[[:space:]]+cap_drop:' "${ROOT}/docker/docker-compose.yml"
grep -Eq '^[[:space:]]+security_opt:' "${ROOT}/docker/docker-compose.yml"
grep -Eq '^[[:space:]]+- webhook$' "${ROOT}/docker/docker-compose.yml"
grep -Eq '^[[:space:]]+HOME:[[:space:]]+/srv/data/home$' "${ROOT}/docker/docker-compose.yml"
grep -Eq '^[[:space:]]+XDG_DATA_HOME:[[:space:]]+/srv/data/xdg/data$' "${ROOT}/docker/docker-compose.yml"
grep -Eq '^[[:space:]]+TGCLI_DATABASE_URL:[[:space:]]+/srv/data/tg.db$' "${ROOT}/docker/docker-compose.yml"
CALL_BAXTER_COMPOSE_BLOCK="$(sed -n '/^  call-baxter:/,/^  caddy:/p' "${ROOT}/docker/docker-compose.yml")"
if grep -Eq '^[[:space:]]+(TGCLI_BOT_TOKEN|TELEGRAM_[A-Z_]+|TG_MEDIA_STORAGE_MODE|WP_[A-Z_]+):' <<<"${CALL_BAXTER_COMPOSE_BLOCK}"; then
  echo 'docker layout error: Call Baxter Compose environment must not override operator runtime variables from docker/.env' >&2
  exit 1
fi
grep -Eq 'poller:[[:space:]]+telegram\.updates' "${ROOT}/docker/config/call-baxter.yml"
grep -Eq 'enabled:[[:space:]]+\$\{TELEGRAM_POLL_ENABLED:-true\}' "${ROOT}/docker/config/call-baxter.yml"
grep -Eq 'execution_heartbeat_seconds:' "${ROOT}/docker/config/call-baxter.yml"
grep -Eq 'orphan_media_cleanup_after_seconds:' "${ROOT}/docker/config/call-baxter.yml"
grep -Eq 'WP_ORPHAN_MEDIA_CLEANUP_AFTER_SECONDS=' "${ROOT}/docker/.env.example"
test -f "${ROOT}/docker/TELEGRAM_WORDPRESS_TUTORIAL.md"
test ! -e "${ROOT}/docker/rules.d/stage-media-group.yml"
