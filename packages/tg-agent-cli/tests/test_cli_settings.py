from __future__ import annotations

import inspect
from pathlib import Path

import pytest

from tg_agent_cli.cli.app import TgCliSettings
from tg_agent_cli.config import resolve_database_path


def test_tg_cli_settings_reuses_shared_app_settings_singleton_for_defaults() -> None:
    source = inspect.getsource(TgCliSettings)

    assert 'AppSettings()' not in source
    assert 'APP_SETTINGS.database_url' in source


def test_resolve_database_path_accepts_absolute_sqlite_uri() -> None:
    assert resolve_database_path('sqlite:///srv/data/foo.db') == Path('/srv/data/foo.db')
    assert resolve_database_path('sqlite:///srv/data/a%20b.db') == Path('/srv/data/a b.db')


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
