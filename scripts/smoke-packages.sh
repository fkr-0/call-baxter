#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION="${1:-}"
VERSION="${VERSION#v}"

if [[ -z "$VERSION" ]]; then
  VERSION="$(python3 - "$ROOT" <<'PY'
from pathlib import Path
import sys
import tomllib

root = Path(sys.argv[1])
with (root / "packages/call-baxter/pyproject.toml").open("rb") as handle:
    print(tomllib.load(handle)["project"]["version"])
PY
)"
fi

VENV="$ROOT/.venv-e2e"
cleanup() {
  rm -rf "$VENV"
}
trap cleanup EXIT
rm -rf "$VENV"

CALL_WHEELS=("$ROOT"/packages/call-baxter/dist/call_baxter-"$VERSION"-*.whl)
TG_WHEELS=("$ROOT"/packages/tg-agent-cli/dist/tg_agent_cli-"$VERSION"-*.whl)
WP_WHEELS=("$ROOT"/packages/wordpress-plugin/dist/cb_wordpress_plugin-"$VERSION"-*.whl)
SOCIAL_WHEELS=("$ROOT"/packages/social-plugin/dist/cb_social_plugin-"$VERSION"-*.whl)

for wheel in "${CALL_WHEELS[@]}" "${TG_WHEELS[@]}" "${WP_WHEELS[@]}" "${SOCIAL_WHEELS[@]}"; do
  if [[ ! -f "$wheel" ]]; then
    echo "package smoke failed: missing release wheel $wheel" >&2
    exit 1
  fi
done

uv venv --python "${PYTHON:-python3}" "$VENV" >/dev/null
uv pip install --python "$VENV/bin/python" \
  "${CALL_WHEELS[@]}" \
  "${TG_WHEELS[@]}" \
  "${WP_WHEELS[@]}" \
  "${SOCIAL_WHEELS[@]}" >/dev/null
uv pip check --python "$VENV/bin/python"

"$VENV/bin/call-baxter" --help >/dev/null
"$VENV/bin/call-baxterd" --help >/dev/null
"$VENV/bin/tg" --help >/dev/null
"$VENV/bin/telegras2" --help >/dev/null

"$VENV/bin/python" - "$VERSION" <<'PY'
from __future__ import annotations

from importlib import import_module
from importlib.metadata import entry_points, version
import sys

expected = sys.argv[1]
for distribution in (
    "call-baxter",
    "tg-agent-cli",
    "cb-wordpress-plugin",
    "cb-social-plugin",
):
    actual = version(distribution)
    if actual != expected:
        raise SystemExit(
            f"package smoke failed: {distribution} expected {expected}, found {actual}"
        )

for module in ("call_baxter", "tg_agent_cli", "cb_wordpress_plugin", "cb_social_plugin"):
    import_module(module)

wordpress = [
    item for item in entry_points(group="call_baxter.plugins") if item.name == "wordpress"
]
if len(wordpress) != 1 or not callable(wordpress[0].load()):
    raise SystemExit("package smoke failed: WordPress plugin entry point is unavailable")

social_plugins = {
    name: [item for item in entry_points(group="call_baxter.plugins") if item.name == name]
    for name in ("bluesky", "mastodon", "x")
}
for name, items in social_plugins.items():
    if len(items) != 1 or not callable(items[0].load()):
        raise SystemExit(f"package smoke failed: {name} plugin entry point is unavailable")
PY

echo "installed package smoke passed for v$VERSION"
