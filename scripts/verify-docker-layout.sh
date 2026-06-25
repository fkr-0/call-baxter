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
