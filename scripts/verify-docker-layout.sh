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
grep -Eq 'poller:[[:space:]]+telegram\.updates' "${ROOT}/docker/config/call-baxter.yml"
grep -Eq 'enabled:[[:space:]]+\$\{TELEGRAM_POLL_ENABLED:-true\}' "${ROOT}/docker/config/call-baxter.yml"
grep -Eq 'execution_heartbeat_seconds:' "${ROOT}/docker/config/call-baxter.yml"
grep -Eq 'orphan_media_cleanup_after_seconds:' "${ROOT}/docker/config/call-baxter.yml"
grep -Eq 'WP_ORPHAN_MEDIA_CLEANUP_AFTER_SECONDS=' "${ROOT}/docker/.env.example"
test -f "${ROOT}/docker/TELEGRAM_WORDPRESS_TUTORIAL.md"
test ! -e "${ROOT}/docker/rules.d/stage-media-group.yml"
