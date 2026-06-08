#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

run_pkg_tests() {
  local pkg="$1"
  echo "== pytest: ${pkg} =="
  (cd "${ROOT}/packages/${pkg}" && uv run --extra dev python -m pytest -q)
}

run_pkg_tests call-baxter
run_pkg_tests tg-agent-cli
run_pkg_tests wordpress-plugin

echo "== compose config =="
(cd "${ROOT}/infra" && docker compose --env-file .env.example config >/dev/null)

echo "== local env files ignored =="
(cd "${ROOT}" && git check-ignore wordpress.env .venv-e2e >/dev/null)
