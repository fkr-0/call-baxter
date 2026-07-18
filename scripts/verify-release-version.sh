#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
EXPECTED_VERSION="${1:-}"
EXPECTED_VERSION="${EXPECTED_VERSION#v}"

python - "${ROOT}" "${EXPECTED_VERSION}" <<'PY'
from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path


root = Path(sys.argv[1])
expected = sys.argv[2] or None

package_files = {
    "call-baxter": root / "packages/call-baxter/pyproject.toml",
    "tg-agent-cli": root / "packages/tg-agent-cli/pyproject.toml",
    "cb-wordpress-plugin": root / "packages/wordpress-plugin/pyproject.toml",
}

versions: dict[str, str] = {}
for package, path in package_files.items():
    with path.open("rb") as handle:
        versions[package] = tomllib.load(handle)["project"]["version"]

unique_versions = set(versions.values())
if len(unique_versions) != 1:
    rendered = ", ".join(f"{name}={version}" for name, version in versions.items())
    raise SystemExit(f"release versions are not coordinated: {rendered}")

version = unique_versions.pop()

init_path = root / "packages/tg-agent-cli/src/tg_agent_cli/__init__.py"
init_match = re.search(
    r'^__version__\s*=\s*["\']([^"\']+)["\']',
    init_path.read_text(encoding="utf-8"),
    flags=re.MULTILINE,
)
if init_match is None or init_match.group(1) != version:
    actual = init_match.group(1) if init_match else "missing"
    raise SystemExit(
        f"tg-agent-cli __version__ mismatch: expected {version}, found {actual}"
    )

changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
if not re.search(rf"^## \[{re.escape(version)}\] - \d{{4}}-\d{{2}}-\d{{2}}$", changelog, re.MULTILINE):
    raise SystemExit(f"CHANGELOG.md has no dated {version} release heading")
if f"/releases/tag/v{version}" not in changelog:
    raise SystemExit(f"CHANGELOG.md has no v{version} release link")

readme = (root / "README.md").read_text(encoding="utf-8")
if f"Release `v{version}`" not in readme:
    raise SystemExit(f"README.md does not identify v{version} as the coordinated release")

if expected is not None and expected != version:
    raise SystemExit(
        f"tag/version mismatch: requested v{expected}, package release is v{version}"
    )

print(f"coordinated release version: v{version}")
PY
