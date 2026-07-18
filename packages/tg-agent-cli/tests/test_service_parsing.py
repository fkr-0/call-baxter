from pathlib import Path

import pytest

from tg_agent_cli.api.client import TelegramBotApi
from tg_agent_cli.services.updates import UpdateQueryService
from tg_agent_cli.store.db import Database


def _insert_update(db: Database, *, ref: str, raw_update: str, received_at: str) -> None:
    bot_id = db.ensure_bot('bot:main', token_hint='test')
    db.execute(
        """
        INSERT INTO tg_updates (
          bot_id, update_id, ref, source, update_type, status,
          raw_update, received_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (bot_id, 1001, ref, 'test', 'message', 'received', raw_update, received_at),
    )


def test_update_query_returns_none_for_invalid_datetime(tmp_path: Path) -> None:
    db = Database(tmp_path / 'state.db')
    db.init_schema()
    _insert_update(db, ref='upd:bad-date', raw_update='{}', received_at='not-a-date')

    rows = UpdateQueryService(db).list_updates()

    assert rows[0].received_at is None


def test_update_query_raises_domain_error_for_corrupt_json(tmp_path: Path) -> None:
    db = Database(tmp_path / 'state.db')
    db.init_schema()
    _insert_update(db, ref='upd:bad-json', raw_update='{broken json', received_at='2026-06-25T08:00:00+00:00')

    with pytest.raises(Exception) as excinfo:
        UpdateQueryService(db).get_update('upd:bad-json')

    assert excinfo.value.__class__.__name__ == 'JsonFieldDecodeError'
    assert 'raw_update' in str(excinfo.value)
    assert 'upd:bad-json' in str(excinfo.value)


def test_table_count_allows_all_schema_tables(tmp_path: Path) -> None:
    db = Database(tmp_path / 'state.db')
    db.init_schema()

    assert db.table_count('tg_message_reactions') == 0
    assert db.table_count('tg_route_executions') == 0
    assert db.table_count('tg_handler_executions') == 0


def test_telegram_bot_api_raises_type_error_for_wrong_result_shape() -> None:
    api = TelegramBotApi('123:test-token')
    api._call = lambda _method, _payload=None: []  # type: ignore[method-assign]

    with pytest.raises(TypeError, match='getMe expected dict result'):
        api.get_me()
