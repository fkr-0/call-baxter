from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from call_baxter.daemon.app import create_app


def _client_with_rule(tmp_path: Path) -> TestClient:
    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir()
    (rules_dir / 'hello.yml').write_text(
        'id: hello-rule\n'
        'enabled: true\n'
        'match:\n'
        '  source: system\n'
        '  kind: system.heartbeat\n'
        'actions:\n'
        '  - kind: system.log\n'
        '    args:\n'
        '      message: hello\n',
        encoding='utf-8',
    )
    config_path = tmp_path / 'config.yml'
    config_path.write_text(
        'plugins:\n'
        '  - call_baxter.plugins.system\n'
        f'rules_dir: {rules_dir}\n'
        'schedules: []\n',
        encoding='utf-8',
    )
    return TestClient(create_app(str(config_path), str(tmp_path / 'cb.db')))


def test_daemon_serves_rules_table_and_editor_preview(tmp_path: Path) -> None:
    client = _client_with_rule(tmp_path)

    response = client.get('/ui/rules')

    assert response.status_code == 200
    assert response.headers['content-type'].startswith('text/html')
    html = response.text
    assert 'Baxter Rules' in html
    assert 'hello-rule' in html
    assert 'system.heartbeat' in html
    assert 'system.log' in html
    assert 'Enabled' in html
    assert 'Rule editor design' in html
    assert 'Parse YAML' in html
    assert 'Validate RuleSpec' in html
    assert 'Compile preview' in html


def test_daemon_serves_rule_detail_with_normalized_preview(tmp_path: Path) -> None:
    client = _client_with_rule(tmp_path)

    response = client.get('/ui/rules/hello-rule')

    assert response.status_code == 200
    assert response.headers['content-type'].startswith('text/html')
    html = response.text
    assert 'Rule: hello-rule' in html
    assert 'Normalized rule JSON' in html
    assert 'system.heartbeat' in html
    assert 'system.log' in html
    assert 'enabled' in html


def test_daemon_validates_rule_yaml_without_saving(tmp_path: Path) -> None:
    client = _client_with_rule(tmp_path)
    yaml_text = (
        'id: draft-rule\n'
        'match:\n'
        '  source: system\n'
        '  kind: system.heartbeat\n'
        'actions:\n'
        '  - kind: system.log\n'
        '    args:\n'
        '      message: draft\n'
    )

    response = client.post('/v1/rules/validate', json={'source': yaml_text})

    assert response.status_code == 200
    payload = response.json()
    assert payload['ok'] is True
    assert payload['rule']['id'] == 'draft-rule'
    assert payload['rule']['match']['kind'] == 'system.heartbeat'
    assert payload['action_kinds'] == ['system.log']


def test_daemon_reports_rule_yaml_validation_errors(tmp_path: Path) -> None:
    client = _client_with_rule(tmp_path)

    response = client.post('/v1/rules/validate', json={'source': 'id: broken\n'})

    assert response.status_code == 200
    payload = response.json()
    assert payload['ok'] is False
    assert payload['errors']
    assert 'match' in payload['errors'][0]


def test_daemon_serves_rule_draft_editor_without_save_controls(tmp_path: Path) -> None:
    client = _client_with_rule(tmp_path)
    response = client.get('/ui/rules/new')
    assert response.status_code == 200
    assert response.headers['content-type'].startswith('text/html')
    html = response.text
    assert 'New rule draft' in html
    assert '<textarea' in html
    assert 'id: draft-rule' in html
    assert 'Validate draft' in html
    assert '/v1/rules/validate' in html
    assert 'Compile preview' in html
    assert 'Draft save validates and writes to rule-drafts only' in html
    assert 'id="save-draft-rule"' in html
    assert 'Save rule' not in html
