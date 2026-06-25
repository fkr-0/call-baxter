#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${ROOT}"

fail() {
  printf 'repo hygiene error: %s\n' "$*" >&2
  exit 1
}

require_ignored() {
  local path
  for path in "$@"; do
    git check-ignore -q -- "$path" || fail "expected ignored path is not ignored: ${path}"
  done
}

print_untracked_and_fail() {
  local untracked
  untracked="$(git ls-files --others --exclude-standard)"
  if [[ -n "${untracked}" ]]; then
    printf 'repo hygiene error: unexpected visible untracked files:\n' >&2
    printf '%s\n' "${untracked}" >&2
    exit 1
  fi
}

scan_strong_secret_shapes() {
  local hits
  hits="$(git grep -nIE \
    -e 'BEGIN (RSA|OPENSSH|PRIVATE|EC) KEY' \
    -e '\b[0-9]{7,}:[A-Za-z0-9_-]{30,}\b' \
    -e '\bAKIA[0-9A-Z]{16}\b' \
    -- ':!*.lock' ':!project-review.yml' || true)"
  if [[ -n "${hits}" ]]; then
    printf 'repo hygiene error: strong secret-shaped content found in tracked files:\n' >&2
    printf '%s\n' "${hits}" | sed -E 's/:.*/:<masked>/' >&2
    exit 1
  fi
}

require_ignored \
  wordpress.env \
  .env \
  infra/.env \
  docker/.env \
  docker/state \
  packages/call-baxter/.env \
  packages/tg-agent-cli/.env \
  .venv-e2e \
  .serena/project.yml \
  baxter-review.yml \
  packages/call-baxter/examples/call-baxter.db

print_untracked_and_fail
scan_strong_secret_shapes
