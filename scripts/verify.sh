#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

echo "== clean patch formatting =="
(cd "$ROOT" && git diff HEAD --check)

echo "== locked dependency graphs =="
for project in \
  packages/call-baxter \
  packages/tg-agent-cli \
  packages/wordpress-plugin \
  packages/social-plugin \
  tools/docs; do
  (cd "$ROOT/$project" && uv lock --check)
done

run_pkg_tests() {
  local pkg="$1"
  echo "== pytest: ${pkg} =="
  (cd "${ROOT}/packages/${pkg}" && uv run --extra dev python -m pytest -q)
}

run_pkg_ruff() {
  local pkg="$1"
  echo "== ruff: ${pkg} =="
  (cd "${ROOT}/packages/${pkg}" && uv run --extra dev ruff check .)
}

run_pkg_mypy() {
  local pkg="$1"
  echo "== mypy: ${pkg} =="
  (cd "${ROOT}/packages/${pkg}" && uv run --extra dev python -m mypy src)
}

run_pkg_build() {
  local pkg="$1"
  echo "== build: ${pkg} =="
  (cd "${ROOT}/packages/${pkg}" && rm -rf dist && uv build --sdist --wheel --out-dir "${ROOT}/packages/${pkg}/dist")
}

run_pkg_tests call-baxter
run_pkg_tests tg-agent-cli
run_pkg_tests wordpress-plugin
run_pkg_tests social-plugin

run_pkg_ruff call-baxter
run_pkg_ruff tg-agent-cli
run_pkg_ruff wordpress-plugin
run_pkg_ruff social-plugin

run_pkg_mypy call-baxter
run_pkg_mypy tg-agent-cli
run_pkg_mypy wordpress-plugin
run_pkg_mypy social-plugin

echo "== coordinated release version =="
bash "${ROOT}/scripts/verify-release-version.sh"

run_pkg_build call-baxter
run_pkg_build tg-agent-cli
run_pkg_build wordpress-plugin
run_pkg_build social-plugin

echo "== installed release artifacts =="
bash "${ROOT}/scripts/smoke-packages.sh"

echo "== compose config =="
(
  cd "${ROOT}/infra"
  docker compose --env-file .env.example config >/dev/null
)

echo "== docker hardening =="
"${ROOT}/scripts/verify-docker-hardening.sh"

echo "== docker subdir layout =="
bash "${ROOT}/scripts/verify-docker-layout.sh"

echo "== infra todo invariants =="
bash "${ROOT}/scripts/verify-infra-todos.sh"

echo "== operational todo acceptance metadata =="
bash "${ROOT}/scripts/verify-operational-todos.sh"

echo "== local env files ignored =="
(cd "${ROOT}" && git check-ignore wordpress.env .venv-e2e >/dev/null)

echo "== repository hygiene =="
bash "${ROOT}/scripts/verify-repo-hygiene.sh"

echo "== documented commands =="
bash "${ROOT}/scripts/verify-docs-commands.sh"

echo "== documentation site and PDF =="
bash "${ROOT}/scripts/build-docs-pdf.sh"

echo "== quality/architecture todo invariants =="
bash "${ROOT}/scripts/verify-qual-arch-todos.sh"

echo "== coverage floors =="
bash "${ROOT}/scripts/verify-coverage.sh"
