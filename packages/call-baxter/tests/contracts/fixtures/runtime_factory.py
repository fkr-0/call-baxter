from __future__ import annotations

from pathlib import Path

from call_baxter.config import RuntimeFileConfig
from call_baxter.runtime import RuntimeApp, build_runtime


def build_telegram_runtime(
    tmp_path: Path,
    *,
    tg_db: Path,
    cb_db_name: str = 'cb.db',
    api_factory: str | None = 'call_baxter.testing.fake_telegram:FakeTelegramApi',
) -> RuntimeApp:
    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir(exist_ok=True)
    config_path = tmp_path / 'config.yml'
    lines = [
        'plugins:',
        '  - call_baxter.plugins.system',
        '  - module: call_baxter.plugins.telegram',
        '    config:',
    ]
    if api_factory is not None:
        lines.append(f'      api_factory: {api_factory}')
    lines.extend(
        [
            f'      projection_database_url: "{tg_db}"',
            f'rules_dir: {rules_dir}',
            'schedules: []',
        ]
    )
    config_path.write_text('\n'.join(lines), encoding='utf-8')
    return build_runtime(
        RuntimeFileConfig.load(config_path),
        database_url=tmp_path / cb_db_name,
    )
