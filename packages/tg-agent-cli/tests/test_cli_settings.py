from __future__ import annotations

import inspect
from pathlib import Path

import pytest

from tg_agent_cli.cli.app import TgCliSettings
from tg_agent_cli.config import resolve_database_path
from tg_agent_cli.store.db import Database


def test_tg_cli_settings_reuses_shared_app_settings_singleton_for_defaults() -> None:
    source = inspect.getsource(TgCliSettings)

    assert 'AppSettings()' not in source
    assert 'APP_SETTINGS.database_url' in source


def test_resolve_database_path_accepts_absolute_sqlite_uri() -> None:
    assert resolve_database_path('sqlite:///srv/data/foo.db') == Path('/srv/data/foo.db')
    assert resolve_database_path('sqlite:///srv/data/a%20b.db') == Path('/srv/data/a b.db')


def test_absolute_sqlite_uri_opens_the_requested_database(tmp_path: Path) -> None:
    database_path = tmp_path / 'nested' / 'projection.db'
    database = Database(f'sqlite://{database_path}')

    database.init_schema()

    assert database.path == database_path.resolve()
    assert database_path.is_file()


@pytest.mark.parametrize(
    'database_url',
    [
        'sqlite://srv/data/foo.db',
        'sqlite:relative.db',
        'sqlite:///srv/data/foo.db?mode=ro',
    ],
)
def test_resolve_database_path_rejects_ambiguous_sqlite_uri(database_url: str) -> None:
    with pytest.raises(ValueError, match='SQLite database URLs'):
        resolve_database_path(database_url)
