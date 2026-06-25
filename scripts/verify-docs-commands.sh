#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${ROOT}"

fail() {
  printf 'docs command verification error: %s\n' "$*" >&2
  exit 1
}

grep -q './scripts/verify.sh' README.md || fail 'README.md does not mention the canonical ./scripts/verify.sh gate'
grep -q 'scripts/verify.sh' bridge.json || fail 'bridge.json does not expose the canonical verify gate'
grep -q 'uvx --with mkdocs-material mkdocs serve' README.md || fail 'README.md does not document local docs preview'
grep -R -q './scripts/verify.sh' .github/workflows || fail 'CI workflows do not call the canonical root gate'
