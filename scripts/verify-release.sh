#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION="${1:-}"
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
VERSION="v${VERSION#v}"

bash "$ROOT/scripts/verify-release-version.sh" "$VERSION"
bash "$ROOT/scripts/verify.sh"
bash "$ROOT/scripts/smoke-container.sh" minimal
bash "$ROOT/scripts/smoke-container.sh" home-control

echo "release verification passed for $VERSION"
