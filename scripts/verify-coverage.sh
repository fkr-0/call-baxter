#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

run_package_coverage() {
  local package_dir="$1"
  local module_name="$2"
  local fail_under="$3"

  echo "== coverage: ${package_dir} >= ${fail_under}% =="
  (
    cd "${ROOT}/${package_dir}"
    uv run --extra dev python -m pytest \
      --cov="${module_name}" \
      --cov-report=term-missing:skip-covered \
      --cov-fail-under="${fail_under}" \
      -q
  )
}

run_package_coverage packages/call-baxter call_baxter 85
run_package_coverage packages/tg-agent-cli tg_agent_cli 69.9
run_package_coverage packages/wordpress-plugin cb_wordpress_plugin 89.5
run_package_coverage packages/social-plugin cb_social_plugin 77
