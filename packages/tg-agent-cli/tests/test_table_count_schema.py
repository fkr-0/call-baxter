from __future__ import annotations

import re
from pathlib import Path

from tg_agent_cli.store.db import Database


def test_table_count_accepts_every_schema_table(tmp_path: Path) -> None:
    db = Database(tmp_path / 'state.db')
    db.init_schema()
    schema_path = Path(__file__).parents[1] / 'src' / 'tg_agent_cli' / 'store' / 'schema.sql'
    schema_tables = set()
    for line in schema_path.read_text(encoding='utf-8').splitlines():
        match = re.match(r'CREATE TABLE(?: IF NOT EXISTS)? ([A-Za-z0-9_]+)', line)
        if match:
            schema_tables.add(match.group(1))

    assert schema_tables
    assert {table: db.table_count(table) for table in schema_tables} == {
        table: 0 for table in schema_tables
    }
