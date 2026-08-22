from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from call_baxter.client import LocalRuntimeClient
from call_baxter.config import RuntimeFileConfig
from call_baxter.daemon.app import create_app
from call_baxter.runtime import build_runtime


def _write_config(tmp_path: Path) -> Path:
    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir()
    config_path = tmp_path / 'config.yml'
    config_path.write_text(
        '\n'.join(
            [
                'plugins:',
                '  - call_baxter.plugins.system',
                f'rules_dir: {rules_dir}',
                'schedules:',
                '  - name: heartbeat-every-minute',
                '    poller: system.heartbeat',
                '    interval_seconds: 60',
                '    config:',
                '      message: scheduled',
            ]
        ),
        encoding='utf-8',
    )
    return config_path


def _normalize(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _normalize(val) for key, val in sorted(value.items()) if key != 'mode'}
    if isinstance(value, list):
        return [_normalize(item) for item in value]
    return value


def _daemon_payload(client: TestClient, method: str, path: str) -> Any:
    response = getattr(client, method)(path)
    assert response.status_code == 200
    return response.json()


def test_read_only_runtime_contracts_match_between_local_client_and_daemon(tmp_path: Path) -> None:
    config_path = _write_config(tmp_path)
    config = RuntimeFileConfig.load(config_path)
    local_runtime = build_runtime(config, tmp_path / 'local.db')
    local = LocalRuntimeClient(local_runtime)

    daemon_app = create_app(str(config_path), str(tmp_path / 'daemon.db'))
    daemon = TestClient(daemon_app)

    checks: list[tuple[str, Callable[[], Any], Callable[[], Any]]] = [
        ('health', local.health, lambda: _daemon_payload(daemon, 'get', '/v1/health')),
        ('plugins', lambda: {'items': local.list_plugins()}, lambda: _daemon_payload(daemon, 'get', '/v1/plugins')),
        ('rules', lambda: {'items': local.list_rules()}, lambda: _daemon_payload(daemon, 'get', '/v1/rules')),
        (
            'event context',
            local.event_context,
            lambda: _daemon_payload(daemon, 'get', '/v1/context/events'),
        ),
        (
            'action context',
            local.action_context,
            lambda: _daemon_payload(daemon, 'get', '/v1/context/actions'),
        ),
        ('events', lambda: {'items': local.list_events()}, lambda: _daemon_payload(daemon, 'get', '/v1/events')),
        ('actions', lambda: {'items': local.list_actions()}, lambda: _daemon_payload(daemon, 'get', '/v1/actions')),
        (
            'policy outcomes',
            local.list_policy_outcomes,
            lambda: _daemon_payload(daemon, 'get', '/v1/policy/outcomes'),
        ),
        ('ingress', lambda: {'items': local.list_ingress()}, lambda: _daemon_payload(daemon, 'get', '/v1/ingress')),
        ('pollers', lambda: {'items': local.list_pollers()}, lambda: _daemon_payload(daemon, 'get', '/v1/pollers')),
        ('schedules', lambda: {'items': local.list_schedules()}, lambda: _daemon_payload(daemon, 'get', '/v1/schedules')),
    ]

    mismatches: list[str] = []
    for label, local_call, daemon_call in checks:
        if _normalize(local_call()) != _normalize(daemon_call()):
            mismatches.append(label)

    assert mismatches == []
