#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
COMPOSE="${ROOT}/infra/docker-compose.yml"
HOME_COMPOSE="${ROOT}/infra/docker-compose.home-control.yml"
CI="${ROOT}/.github/workflows/ci.yml"
RELEASE_CI="${ROOT}/.github/workflows/release.yml"

require_grep() {
  local pattern="$1"
  local file="$2"
  local message="$3"
  if ! grep -Eq -- "$pattern" "$file"; then
    echo "infra verification error: ${message}" >&2
    exit 1
  fi
}

for version in '3.11' '3.12' '3.13'; do
  require_grep "- \"${version}\"" "$CI" "CI must include Python ${version} in the test matrix"
done
require_grep '^concurrency:' "$CI" 'CI workflow must define a concurrency group'
require_grep 'cancel-in-progress:[[:space:]]+true' "$CI" 'CI concurrency must cancel in-progress duplicate runs'
require_grep 'docker build -f infra/Dockerfile \.' "$CI" 'CI must build the Docker image'
require_grep 'smoke-container.sh minimal' "$CI" 'CI must smoke-test the minimal container'
require_grep 'smoke-container.sh home-control' "$CI" 'CI must smoke-test the Home Control container'
require_grep 'verify-release.sh' "$RELEASE_CI" 'tag releases must run the complete release gate before publishing'
require_grep 'needs:[[:space:]]+verify' "$RELEASE_CI" 'release artifact builds must depend on the release gate'

require_grep 'TGCLI_BOT_TOKEN:[[:space:]]+[$]\{TGCLI_BOT_TOKEN:[?]TGCLI_BOT_TOKEN is required\}' "$COMPOSE" 'TGCLI_BOT_TOKEN must be required in Compose'
require_grep 'TELEGRAM_WEBHOOK_SECRET:[[:space:]]+[$]\{TELEGRAM_WEBHOOK_SECRET:[?]TELEGRAM_WEBHOOK_SECRET is required\}' "$COMPOSE" 'TELEGRAM_WEBHOOK_SECRET must be required in Compose'
require_grep 'condition:[[:space:]]+service_healthy' "$COMPOSE" 'caddy must depend on call-baxter service health'
require_grep '^      - ../rules.d:/srv/rules.d:ro$' "$COMPOSE" 'Compose must mount repo-root rules.d read-only'
require_grep '^      - ./rules.d:/srv/rules.d:ro$' "$HOME_COMPOSE" 'Home Control Compose must mount its production rules read-only'
require_grep '^      - ./deploy/home-control.yml:/srv/config/call-baxter.yml:ro$' "$HOME_COMPOSE" 'Home Control Compose must activate the Home Control runtime config'
require_grep 'HOME_CONTROL_ALLOWED_USER_IDS:[[:space:]]+[$]\{HOME_CONTROL_ALLOWED_USER_IDS:[?]' "$HOME_COMPOSE" 'Home Control user allowlist must be required'
require_grep 'HOME_CONTROL_GATEWAY_TOKEN:[[:space:]]+[$]\{HOME_CONTROL_GATEWAY_TOKEN:[?]' "$HOME_COMPOSE" 'Home Control gateway token must be required'

COMPOSE_JSON="$(mktemp)"
trap 'rm -f "${COMPOSE_JSON}"' EXIT
(
  cd "${ROOT}/infra"
  docker compose --env-file .env.example -f docker-compose.yml config --format json
) >"${COMPOSE_JSON}"
python3 - "${COMPOSE_JSON}" <<'PY'
from __future__ import annotations
import json
import sys
from pathlib import Path

compose = json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))
caddy = compose.get('services', {}).get('caddy', {})
required = {
    'user': '10001:10001',
    'read_only': True,
    'cap_drop': ['ALL'],
    'cap_add': ['NET_BIND_SERVICE'],
    'security_opt': ['no-new-privileges:true'],
}
for key, expected in required.items():
    actual = caddy.get(key)
    if actual != expected:
        raise SystemExit(f'infra verification error: caddy.{key} expected {expected!r}, got {actual!r}')
if '/tmp' not in caddy.get('tmpfs', []):
    raise SystemExit('infra verification error: caddy must mount /tmp as tmpfs')
PY

if [[ -e "${ROOT}/.env.example" ]]; then
  echo 'infra verification error: root .env.example duplicates infra/.env.example' >&2
  exit 1
fi

test -f "${ROOT}/infra/.env.home-control.example" || {
  echo 'infra verification error: Home Control example environment is missing' >&2
  exit 1
}
