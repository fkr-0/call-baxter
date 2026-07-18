#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${ROOT}"

fail() {
  printf 'docs command verification error: %s\n' "$*" >&2
  exit 1
}

grep -q './scripts/verify.sh' README.md || fail 'README.md does not mention the canonical ./scripts/verify.sh gate'
grep -q './scripts/verify-infra-todos.sh' README.md || fail 'README.md does not mention the infra todo verification gate'
grep -q './scripts/verify-qual-arch-todos.sh' README.md || fail 'README.md does not mention the quality/architecture todo verification gate'
grep -q 'scripts/verify.sh' bridge.json || fail 'bridge.json does not expose the canonical verify gate'
grep -q 'scripts/verify-infra-todos.sh' bridge.json || fail 'bridge.json does not expose the infra todo gate'
grep -q 'scripts/verify-qual-arch-todos.sh' bridge.json || fail 'bridge.json does not expose the quality/architecture todo gate'
grep -q 'uvx --with mkdocs-material mkdocs serve' README.md || fail 'README.md does not document local docs preview'
grep -q 'CALL_BAXTER_API_KEY' README.md || fail 'README.md does not document CALL_BAXTER_API_KEY'
grep -q 'CALL_BAXTER_INGRESS_TOKEN' README.md || fail 'README.md does not document CALL_BAXTER_INGRESS_TOKEN'
grep -q 'allowed_subcommands' README.md || fail 'README.md does not document zrok allowed_subcommands'
grep -R -q './scripts/verify.sh' .github/workflows || fail 'CI workflows do not call the canonical root gate'
