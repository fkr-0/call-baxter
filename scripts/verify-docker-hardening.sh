#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DOCKERFILE="${ROOT}/infra/Dockerfile"
COMPOSE="${ROOT}/infra/docker-compose.yml"

grep -Eq '^USER[[:space:]]+call-baxter$' "${DOCKERFILE}"
grep -Eq '^HEALTHCHECK[[:space:]]+' "${DOCKERFILE}"
grep -Eq '^[[:space:]]+user:[[:space:]]+"?10001:10001"?$' "${COMPOSE}"
grep -Eq '^[[:space:]]+read_only:[[:space:]]+true$' "${COMPOSE}"
grep -Eq '^[[:space:]]+cap_drop:' "${COMPOSE}"
grep -Eq '^[[:space:]]+security_opt:' "${COMPOSE}"
grep -Eq '^[[:space:]]+HOME:[[:space:]]+/srv/data/home$' "${COMPOSE}"
grep -Eq '^[[:space:]]+TGCLI_DATABASE_URL:[[:space:]]+/srv/data/tg.db$' "${COMPOSE}"
grep -Eq '^ENV .*HOME=/srv/data/home|^[[:space:]]+HOME=/srv/data/home' "${DOCKERFILE}"
