from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from call_baxter.daemon.app import create_app

RULE_YAML = """id: sample-rule
enabled: true
match:
  source: system
  kind: system.heartbeat
actions:
  - kind: system.log
    args:
      message: hello
"""


def _client(tmp_path: Path) -> TestClient:
    rules_dir = tmp_path / "rules.d"
    rules_dir.mkdir()
    config_path = tmp_path / "config.yml"
    config_path.write_text(
        "plugins:\n"
        "  - call_baxter.plugins.system\n"
        f"rules_dir: {rules_dir}\n"
        "schedules: []\n",
        encoding="utf-8",
    )
    return TestClient(create_app(str(config_path), str(tmp_path / "cb.db")))


def test_rule_dry_run_endpoint_reports_match_and_actions(tmp_path):
    client = _client(tmp_path)
    response = client.post(
        "/v1/rules/dry-run",
        json={
            "source": RULE_YAML,
            "event": {"source": "system", "kind": "system.heartbeat", "attrs": {}},
        },
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["matched"] is True
    assert payload["action_kinds"] == ["system.log"]


def test_rule_dry_run_endpoint_reports_no_match(tmp_path):
    client = _client(tmp_path)
    response = client.post(
        "/v1/rules/dry-run",
        json={
            "source": RULE_YAML,
            "event": {"source": "system", "kind": "other.event", "attrs": {}},
        },
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["matched"] is False
    assert payload["actions"] == []


def test_rule_editor_exposes_dry_run_and_save_draft_controls(tmp_path):
    client = _client(tmp_path)
    response = client.get("/ui/rules/new")
    assert response.status_code == 200
    html = response.text
    assert 'id="sample-event"' in html
    assert 'id="dry-run-rule"' in html
    assert 'id="dry-run-output"' in html
    assert 'data-dry-run-endpoint="/v1/rules/dry-run"' in html
    assert 'id="save-draft-rule"' in html
    assert 'id="save-draft-output"' in html
    assert 'data-save-draft-endpoint="/v1/rules/drafts"' in html


def test_save_rule_draft_endpoint_writes_inactive_validated_draft(tmp_path):
    client = _client(tmp_path)
    response = client.post("/v1/rules/drafts", json={"source": RULE_YAML, "name": "sample rule"})
    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["draft_id"] == "sample-rule"
    path = tmp_path / "rule-drafts" / "sample-rule.yml"
    assert path.exists()
    assert path.read_text(encoding="utf-8") == RULE_YAML
    assert not (tmp_path / "rules" / "sample-rule.yml").exists()


def test_rule_drafts_page_lists_saved_drafts_without_activation(tmp_path: Path) -> None:
    client = _client(tmp_path)
    client.post('/v1/rules/drafts', json={'source': RULE_YAML, 'name': 'sample rule'})

    response = client.get('/ui/rules/drafts')

    assert response.status_code == 200
    html = response.text
    assert 'Rule Drafts' in html
    assert 'sample-rule' in html
    assert 'sample-rule.yml' in html
    assert '/ui/rules/drafts/sample-rule' in html


def test_rule_draft_detail_page_shows_saved_yaml_and_preview(tmp_path: Path) -> None:
    client = _client(tmp_path)
    client.post('/v1/rules/drafts', json={'source': RULE_YAML, 'name': 'sample rule'})

    response = client.get('/ui/rules/drafts/sample-rule')

    assert response.status_code == 200
    html = response.text
    assert 'Draft: sample-rule' in html
    assert 'Rule YAML' in html
    assert 'Compile preview' in html
    assert 'system.heartbeat' in html
    assert 'system.log' in html
