#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${ROOT}"

fail() {
  printf 'docs command verification error: %s\n' "$*" >&2
  exit 1
}

grep -q './scripts/verify.sh' README.md || fail 'README.md does not mention the canonical ./scripts/verify.sh gate'
grep -q './scripts/verify-release.sh v' README.md || fail 'README.md does not mention the release verification gate'
grep -q './scripts/smoke-packages.sh' README.md || fail 'README.md does not mention installed-wheel smoke verification'
grep -q 'SHA256SUMS' README.md || fail 'README.md does not document release checksums'
grep -q './scripts/verify-infra-todos.sh' README.md || fail 'README.md does not mention the infra todo verification gate'
grep -q './scripts/verify-qual-arch-todos.sh' README.md || fail 'README.md does not mention the quality/architecture todo verification gate'
grep -q 'scripts/verify.sh' bridge.json || fail 'bridge.json does not expose the canonical verify gate'
grep -q 'scripts/verify-release.sh' bridge.json || fail 'bridge.json does not expose the release gate'
grep -q 'scripts/smoke-packages.sh' bridge.json || fail 'bridge.json does not expose installed-wheel smoke verification'
grep -q 'SHA256SUMS' .github/workflows/release.yml || fail 'release workflow does not publish checksums'
grep -q 'call-baxter-documentation.pdf' .github/workflows/release.yml || fail 'release workflow does not publish the verified PDF'
grep -q 'scripts/verify-infra-todos.sh' bridge.json || fail 'bridge.json does not expose the infra todo gate'
grep -q 'scripts/verify-qual-arch-todos.sh' bridge.json || fail 'bridge.json does not expose the quality/architecture todo gate'
grep -q 'uv run --project tools/docs --locked mkdocs serve' README.md || fail 'README.md does not document the locked local docs preview'
grep -q './scripts/build-docs.sh' README.md || fail 'README.md does not document the strict site build'
grep -q './scripts/build-docs-pdf.sh' README.md || fail 'README.md does not document the PDF build'
grep -q 'CALL_BAXTER_API_KEY' README.md || fail 'README.md does not document CALL_BAXTER_API_KEY'
grep -q 'CALL_BAXTER_INGRESS_TOKEN' README.md || fail 'README.md does not document CALL_BAXTER_INGRESS_TOKEN'
grep -q 'allowed_subcommands' README.md || fail 'README.md does not document zrok allowed_subcommands'
grep -q 'docker/TELEGRAM_WORDPRESS_TUTORIAL.md' README.md || fail 'README.md does not link the complete Docker tutorial'
grep -q 'docker-compose.home-control.yml' infra/deploy/README.md || fail 'Home Control docs do not use the shipped Compose override'
grep -q '.env.home-control.example' infra/deploy/README.md || fail 'Home Control docs do not use the shipped example environment'
grep -q 'Telegram to WordPress with Docker' mkdocs.yml || fail 'MkDocs navigation does not expose the complete Docker tutorial'
grep -q 'check_paths: true' mkdocs.yml || fail 'MkDocs snippet paths are not validated'
grep -Eq '^[[:space:]]*- search:' mkdocs.yml || fail 'MkDocs search plugin is not explicitly configured'
grep -q 'search.suggest' mkdocs.yml || fail 'MkDocs search suggestions are not enabled'
grep -q 'search.highlight' mkdocs.yml || fail 'MkDocs search highlighting is not enabled'
grep -q 'search.share' mkdocs.yml || fail 'MkDocs shareable search URLs are not enabled'
grep -Eq '^[[:space:]]*- to-pdf:' mkdocs.yml || fail 'MkDocs PDF plugin is not configured'
grep -q 'enabled_if_env: ENABLE_PDF_EXPORT' mkdocs.yml || fail 'PDF rendering is not environment-gated'
grep -q 'output_path: assets/call-baxter-documentation.pdf' mkdocs.yml || fail 'PDF output path is not stable'
test -f tools/docs/uv.lock || fail 'locked docs environment is missing'
test -x scripts/build-docs.sh || fail 'HTML documentation build script is not executable'
test -x scripts/build-docs-pdf.sh || fail 'PDF documentation build script is not executable'
grep -q 'scripts/build-docs.sh' bridge.json || fail 'bridge.json does not expose the site build'
grep -q 'scripts/build-docs-pdf.sh' bridge.json || fail 'bridge.json does not expose the PDF build'
grep -R -q 'scripts/build-docs-pdf.sh' .github/workflows || fail 'CI workflows do not build the PDF artifact'
if grep -R -q -- '--8<-- "\.\./' docs; then
  fail 'MkDocs wrappers contain file-relative snippet paths instead of repository-root paths'
fi
grep -q 'TELEGRAM_POLL_ENABLED=true' docker/TELEGRAM_WORDPRESS_TUTORIAL.md || fail 'Docker tutorial does not document polling-first setup'
grep -q 'docker compose --profile webhook' docker/TELEGRAM_WORDPRESS_TUTORIAL.md || fail 'Docker tutorial does not document webhook profile startup'
grep -q 'wordpress.cleanup_orphan_media' docker/TELEGRAM_WORDPRESS_TUTORIAL.md || fail 'Docker tutorial does not document WordPress media reconciliation'
grep -q 'execution_heartbeat_seconds' packages/call-baxter/docs/architecture.md || fail 'Call Baxter architecture does not document renewable schedule leases'
grep -q 'Atomic projection visibility' packages/tg-agent-cli/docs/architecture.md || fail 'Telegram architecture does not document atomic projection commits'
grep -q 'publication_media' packages/wordpress-plugin/docs/architecture.md || fail 'WordPress architecture does not document the publication-media ledger'
if grep -q 'cd infra' packages/wordpress-plugin/docs/e2e-telegram-webhook-to-wordpress.md; then
  fail 'WordPress E2E guide still points at the minimal infra stack'
fi
if grep -R -q 'cite' docs packages/*/docs; then
  fail 'documentation contains unresolved assistant citation markers'
fi
grep -R -q './scripts/verify.sh' .github/workflows || fail 'CI workflows do not call the canonical root gate'
