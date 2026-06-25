from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from call_baxter.daemon.app import create_app


def test_rule_draft_editor_has_interactive_validation_preview(tmp_path: Path) -> None:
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
    client = TestClient(create_app(str(config_path), str(tmp_path / "cb.db")))

    response = client.get("/ui/rules/new")

    assert response.status_code == 200
    html = response.text
    assert 'id="rule-editor"' in html
    assert 'id="rule-source"' in html
    assert 'id="validate-rule"' in html
    assert 'id="validation-output"' in html
    assert 'aria-live="polite"' in html
    assert 'data-validate-endpoint="/v1/rules/validate"' in html
    assert "fetch(endpoint" in html
    assert "normalized RuleSpec" in html
