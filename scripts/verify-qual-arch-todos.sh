#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

python3 - <<'PY' "${ROOT}"
from __future__ import annotations
import ast
import re
import sys
from pathlib import Path

root = Path(sys.argv[1])
services_dir = root / 'packages/tg-agent-cli/src/tg_agent_cli/services'
offenders: list[str] = []
for path in sorted(services_dir.glob('*.py')):
    if path.name == 'parsing.py':
        continue
    source = path.read_text(encoding='utf-8')
    if 'json.loads(' in source or 'datetime.fromisoformat(' in source or 'def _parse_dt' in source:
        offenders.append(str(path.relative_to(root)))
if offenders:
    raise SystemExit('quality verification error: services bypass shared parsing helpers: ' + ', '.join(offenders))

client_path = root / 'packages/tg-agent-cli/src/tg_agent_cli/api/client.py'
client_tree = ast.parse(client_path.read_text(encoding='utf-8'))
assert_lines = [str(node.lineno) for node in ast.walk(client_tree) if isinstance(node, ast.Assert)]
if assert_lines:
    raise SystemExit('quality verification error: TelegramBotApi contains assert statements at lines ' + ', '.join(assert_lines))

db_path = root / 'packages/tg-agent-cli/src/tg_agent_cli/store/db.py'
schema_path = root / 'packages/tg-agent-cli/src/tg_agent_cli/store/schema.sql'
db_tree = ast.parse(db_path.read_text(encoding='utf-8'))
allowed: set[str] | None = None
for node in ast.walk(db_tree):
    value_node = None
    if isinstance(node, ast.Assign):
        if any(isinstance(target, ast.Name) and target.id == '_ALLOWED_TABLES' for target in node.targets):
            value_node = node.value
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == '_ALLOWED_TABLES':
        value_node = node.value
    if isinstance(value_node, ast.Call) and isinstance(value_node.func, ast.Name) and value_node.func.id == 'frozenset' and value_node.args:
        value_node = value_node.args[0]
    if value_node is not None:
        allowed = set(ast.literal_eval(value_node))
if allowed is None:
    raise SystemExit('quality verification error: _ALLOWED_TABLES not found')
schema_tables = set()
for line in schema_path.read_text(encoding='utf-8').splitlines():
    match = re.match(r'CREATE TABLE(?: IF NOT EXISTS)? ([A-Za-z0-9_]+)', line)
    if match:
        schema_tables.add(match.group(1))
missing = sorted(schema_tables - allowed)
if missing:
    raise SystemExit('quality verification error: _ALLOWED_TABLES missing: ' + ', '.join(missing))
PY
