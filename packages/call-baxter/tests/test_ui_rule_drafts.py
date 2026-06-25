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


def test_save_rule_draft_validates_and_writes_atomically(tmp_path: Path) -> None:
    client = _client(tmp_path)
    source = 'id: drafted\nmatch:\n  source: system\n  kind: system.heartbeat\nactions:\n  - kind: system.log\n'

    response = client.post('/v1/rules/drafts', json={'source': source, 'name': 'drafted'})

    assert response.status_code == 200
    payload = response.json()
    assert payload['ok'] is True
    assert payload['draft_id'] == 'drafted'
    draft_path = tmp_path / 'rule-drafts' / 'drafted.yml'
    assert Path(payload['path']) == draft_path
    assert draft_path.read_text(encoding='utf-8') == source
    assert not list((tmp_path / 'rules.d').glob('*.yml'))


def test_save_rule_draft_rejects_invalid_yaml_without_writing(tmp_path: Path) -> None:
    client = _client(tmp_path)

    response = client.post('/v1/rules/drafts', json={'source': 'id: broken\nmatch: []\n', 'name': 'broken'})

    assert response.status_code == 200
    payload = response.json()
    assert payload['ok'] is False
    assert payload['path'] is None
    assert not (tmp_path / 'rule-drafts' / 'broken.yml').exists()


def test_rule_editor_exposes_save_draft_controls(tmp_path: Path) -> None:
    response = _client(tmp_path).get('/ui/rules/new')

    assert response.status_code == 200
    html = response.text
    assert 'id="save-draft-rule"' in html
    assert 'id="save-draft-output"' in html
    assert 'name="draft-name"' in html
    assert 'data-save-draft-endpoint="/v1/rules/drafts"' in html
    assert 'form.dataset.saveDraftEndpoint' in html
    assert "JSON.stringify({source: source.value, name: draftName.value})" in html
