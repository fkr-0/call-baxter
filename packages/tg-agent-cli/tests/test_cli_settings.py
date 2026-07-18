from __future__ import annotations

import inspect

from tg_agent_cli.cli.app import TgCliSettings


def test_tg_cli_settings_reuses_shared_app_settings_singleton_for_defaults() -> None:
    source = inspect.getsource(TgCliSettings)

    assert 'AppSettings()' not in source
    assert 'APP_SETTINGS.database_url' in source
