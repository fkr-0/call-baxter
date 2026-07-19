#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

(
  cd "${ROOT}/packages/call-baxter"
  uv run --extra dev python - "${ROOT}" <<'PY'
from __future__ import annotations

import re
import sys
from pathlib import Path

import yaml


root = Path(sys.argv[1])
todo_path = root / "TODO.yml"
items = yaml.safe_load(todo_path.read_text(encoding="utf-8"))
if not isinstance(items, list):
    raise SystemExit("TODO.yml must contain a top-level list")

expected_ids = {
    "ASYNC-001",
    "ASYNC-002",
    "ASYNC-003",
    "OPS-001",
    "OPS-002",
    "OPS-003",
    "OPS-004",
    "OPS-005",
}
actual_ids = {item.get("id") for item in items if isinstance(item, dict)}
if actual_ids != expected_ids:
    raise SystemExit(
        f"operational TODO IDs changed: expected {sorted(expected_ids)}, found {sorted(actual_ids)}"
    )

for item in items:
    todo_id = item["id"]
    if item.get("status") != "done":
        raise SystemExit(f"{todo_id} is not done")
    if item.get("resolved_in") != "0.7.0":
        raise SystemExit(f"{todo_id} has unexpected resolved_in: {item.get('resolved_in')}")
    if item.get("validated_in") != "0.7.1":
        raise SystemExit(f"{todo_id} is not validated in 0.7.1")
    tests = item.get("regression_tests")
    if not isinstance(tests, list) or not tests:
        raise SystemExit(f"{todo_id} has no regression_tests")
    for nodeid in tests:
        if not isinstance(nodeid, str) or "::" not in nodeid:
            raise SystemExit(f"{todo_id} has invalid pytest node id: {nodeid!r}")
        relative_path, test_name = nodeid.split("::", 1)
        test_path = root / relative_path
        if not test_path.is_file():
            raise SystemExit(f"{todo_id} references missing test file: {relative_path}")
        source = test_path.read_text(encoding="utf-8")
        if re.search(rf"^def {re.escape(test_name)}\(", source, re.MULTILINE) is None:
            raise SystemExit(f"{todo_id} references missing test: {nodeid}")

print("operational TODO acceptance metadata: 8 done, 8 validated in v0.7.1")
PY
)
