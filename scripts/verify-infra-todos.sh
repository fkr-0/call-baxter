#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
COMPOSE="${ROOT}/infra/docker-compose.yml"
CI="${ROOT}/.github/workflows/ci.yml"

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

require_grep 'TGCLI_BOT_TOKEN:[[:space:]]+[$]\{TGCLI_BOT_TOKEN:[?]TGCLI_BOT_TOKEN is required\}' "$COMPOSE" 'TGCLI_BOT_TOKEN must be required in Compose'
require_grep 'TELEGRAM_WEBHOOK_SECRET:[[:space:]]+[$]\{TELEGRAM_WEBHOOK_SECRET:[?]TELEGRAM_WEBHOOK_SECRET is required\}' "$COMPOSE" 'TELEGRAM_WEBHOOK_SECRET must be required in Compose'
require_grep 'condition:[[:space:]]+service_healthy' "$COMPOSE" 'caddy must depend on call-baxter service health'
require_grep '^      - ../rules.d:/srv/rules.d:ro$' "$COMPOSE" 'Compose must mount repo-root rules.d read-only'

python3 - <<'PY' "$COMPOSE"
from __future__ import annotations
import sys
from pathlib import Path
import yaml

compose = yaml.safe_load(Path(sys.argv[1]).read_text(encoding='utf-8'))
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
