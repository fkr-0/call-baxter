from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from call_baxter.daemon.app import create_app


def _client(tmp_path: Path) -> TestClient:
    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir()
    config_path = tmp_path / 'config.yml'
    config_path.write_text(
        'plugins:\n'
        '  - call_baxter.plugins.system\n'
        f'rules_dir: {rules_dir}\n'
        'schedules: []\n',
        encoding='utf-8',
    )
    return TestClient(create_app(str(config_path), str(tmp_path / 'cb.db')))


def test_rule_dry_run_matches_sample_event(tmp_path: Path) -> None:
    client = _client(tmp_path)
    rule = "id: dry\nmatch:\n  source: system\n  kind: system.heartbeat\nactions:\n  - kind: system.log\n"
    event = {'source': 'system', 'kind': 'system.heartbeat', 'attrs': {}}
    response = client.post('/v1/rules/dry-run', json={'source': rule, 'event': event})
    assert response.status_code == 200
    payload = response.json()
    assert payload['ok'] is True
    assert payload['matched'] is True
    assert payload['action_kinds'] == ['system.log']


def test_rule_dry_run_matches_runtime_wildcard_semantics(tmp_path: Path) -> None:
    client = _client(tmp_path)
    rule = "id: wildcard\nmatch:\n  kind: telegram.*\nactions:\n  - kind: system.log\n"
    event = {'source': 'telegram', 'kind': 'telegram.message.new', 'attrs': {}}

    response = client.post('/v1/rules/dry-run', json={'source': rule, 'event': event})

    assert response.status_code == 200
    assert response.json()['matched'] is True


def test_rule_editor_exposes_dry_run_controls(tmp_path: Path) -> None:
    response = _client(tmp_path).get('/ui/rules/new')
    assert response.status_code == 200
    html = response.text
    assert 'id="sample-event"' in html
    assert 'id="dry-run-rule"' in html
    assert 'id="dry-run-output"' in html
    assert 'data-dry-run-endpoint="/v1/rules/dry-run"' in html
