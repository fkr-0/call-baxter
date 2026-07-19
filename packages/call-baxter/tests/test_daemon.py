from pathlib import Path
import logging
import time
from typing import Any

from fastapi.testclient import TestClient
import pytest

from call_baxter.daemon.app import create_app
from call_baxter.models import IngressResult


def test_daemon_exposes_health_and_ingress(tmp_path: Path) -> None:
    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir()
    config_path = tmp_path / 'config.yml'
    config_path.write_text(
        '\n'.join(
            [
                'plugins:',
                '  - call_baxter.plugins.system',
                '  - call_baxter.plugins.telegram',
                f'rules_dir: {rules_dir}',
                'schedules: []',
            ]
        ),
        encoding='utf-8',
    )
    app = create_app(str(config_path), str(tmp_path / 'state.db'))
    client = TestClient(app)

    health = client.get('/v1/health')
    assert health.status_code == 200
    assert health.json()['ok'] is True

    ingress = client.post(
        '/v1/ingress/telegram.update',
        json={
            'payload': {
                'update_id': 1,
                'message': {
                    'message_id': 99,
                    'date': 1710000000,
                    'text': 'hello',
                    'chat': {'id': 123, 'type': 'private'},
                    'from': {'id': 7, 'is_bot': False, 'first_name': 'Alice'},
                }
            }
        },
    )
    assert ingress.status_code == 200
    assert ingress.json()['emitted_refs']


def test_webhook_and_poll_alias_routes(tmp_path: Path) -> None:
    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir()
    config_path = tmp_path / 'config.yml'
    config_path.write_text(
        '\n'.join(
            [
                'plugins:',
                '  - call_baxter.plugins.system',
                '  - call_baxter.plugins.telegram',
                f'rules_dir: {rules_dir}',
                'schedules: []',
            ]
        ),
        encoding='utf-8',
    )
    app = create_app(str(config_path), str(tmp_path / 'cb.db'))
    client = TestClient(app)

    resp = client.post(
        '/v1/webhooks/telegram.update',
        json={
            'payload': {
                'update_id': 1,
                'message': {
                    'message_id': 99,
                    'date': 1710000000,
                    'text': 'hello',
                    'chat': {'id': 123, 'type': 'private'},
                    'from': {'id': 7, 'is_bot': False, 'first_name': 'Alice'},
                }
            }
        },
    )
    assert resp.status_code == 200
    resp2 = client.post('/v1/poll/system.heartbeat', json={'config': {'message': 'poll'}})
    assert resp2.status_code == 200


def test_webhook_acknowledges_slow_ingress_before_processing_completes(
    tmp_path: Path,
    monkeypatch: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv('CALL_BAXTER_SCHEDULER_ENABLED', 'false')
    monkeypatch.setenv('CALL_BAXTER_CONFIG_RELOAD_ENABLED', 'false')
    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir()
    config_path = tmp_path / 'config.yml'
    config_path.write_text(
        f'plugins: []\nrules_dir: {rules_dir}\nschedules: []\n',
        encoding='utf-8',
    )
    app = create_app(str(config_path), str(tmp_path / 'cb.db'))

    class SlowRuntime:
        def list_ingress(self) -> list[dict[str, str]]:
            return [{'name': 'slow.ingress'}]

        def run_ingress(self, name: str, payload: dict[str, Any]) -> IngressResult:
            assert name == 'slow.ingress'
            assert payload == {'value': 42}
            time.sleep(0.25)
            return IngressResult(
                ingress_name=name,
                emitted_refs=['evt:1'],
                matched_rule_ids=['slow-rule'],
                action_refs=['act:1'],
            )

        def list_actions(self) -> list[dict[str, Any]]:
            return [
                {
                    'ref': 'act:1',
                    'kind': 'slow.action',
                    'status': 'error',
                    'error': 'simulated failure',
                }
            ]

    with TestClient(app) as client:
        app.state.runtime = SlowRuntime()
        caplog.set_level(logging.INFO, logger='call_baxter.daemon.app')
        started = time.monotonic()
        response = client.post('/v1/webhooks/slow.ingress', json={'value': 42})
        elapsed = time.monotonic() - started

        assert response.status_code == 200
        assert elapsed < 0.05
        receipt_ref = response.json()['ref']
        assert response.json() == {
            'accepted': True,
            'ref': receipt_ref,
            'status': 'accepted',
        }

        deadline = time.monotonic() + 2
        receipt: dict[str, Any] = {}
        while time.monotonic() < deadline:
            receipt_response = client.get(f'/v1/ingress/results/{receipt_ref}')
            assert receipt_response.status_code == 200
            receipt = receipt_response.json()
            if receipt['status'] == 'complete':
                break
            time.sleep(0.02)

        assert receipt['status'] == 'complete'
        assert receipt['result']['emitted_refs'] == ['evt:1']
        assert receipt['result']['matched_rule_ids'] == ['slow-rule']
        completion = [
            record
            for record in caplog.records
            if 'Ingress processing completed' in record.message
        ]
        assert completion
        assert completion[-1].levelno == logging.WARNING
        assert "'status': 'error'" in completion[-1].message


def test_webhook_records_and_logs_background_ingress_failure(
    tmp_path: Path,
    monkeypatch: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv('CALL_BAXTER_SCHEDULER_ENABLED', 'false')
    monkeypatch.setenv('CALL_BAXTER_CONFIG_RELOAD_ENABLED', 'false')
    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir()
    config_path = tmp_path / 'config.yml'
    config_path.write_text(
        f'plugins: []\nrules_dir: {rules_dir}\nschedules: []\n',
        encoding='utf-8',
    )
    app = create_app(str(config_path), str(tmp_path / 'cb.db'))

    class BrokenRuntime:
        def list_ingress(self) -> list[dict[str, str]]:
            return [{'name': 'broken.ingress'}]

        def run_ingress(self, name: str, payload: dict[str, Any]) -> IngressResult:
            raise RuntimeError('background boom')

    with TestClient(app) as client:
        app.state.runtime = BrokenRuntime()
        caplog.set_level(logging.ERROR, logger='call_baxter.daemon.app')
        response = client.post('/v1/webhooks/broken.ingress', json={})
        receipt_ref = response.json()['ref']

        deadline = time.monotonic() + 2
        receipt: dict[str, Any] = {}
        while time.monotonic() < deadline:
            receipt = client.get(f'/v1/ingress/results/{receipt_ref}').json()
            if receipt['status'] == 'failed':
                break
            time.sleep(0.01)

    assert response.status_code == 200
    assert receipt['status'] == 'failed'
    assert receipt['error'] == 'background boom'
    assert any('Ingress processing failed' in record.message for record in caplog.records)


def test_webhook_can_request_synchronous_result(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setenv('CALL_BAXTER_SCHEDULER_ENABLED', 'false')
    monkeypatch.setenv('CALL_BAXTER_CONFIG_RELOAD_ENABLED', 'false')
    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir()
    config_path = tmp_path / 'config.yml'
    config_path.write_text(
        f'plugins: []\nrules_dir: {rules_dir}\nschedules: []\n',
        encoding='utf-8',
    )
    app = create_app(str(config_path), str(tmp_path / 'cb.db'))

    class RuntimeStub:
        def list_ingress(self) -> list[dict[str, str]]:
            return [{'name': 'test.ingress'}]

        def run_ingress(self, name: str, payload: dict[str, Any]) -> IngressResult:
            return IngressResult(ingress_name=name, emitted_refs=['evt:9'])

        def list_actions(self) -> list[dict[str, Any]]:
            return []

    with TestClient(app) as client:
        app.state.runtime = RuntimeStub()
        response = client.post('/v1/webhooks/test.ingress?async=false', json={})

    assert response.status_code == 200
    assert response.json()['ingress_name'] == 'test.ingress'
    assert response.json()['emitted_refs'] == ['evt:9']


def test_daemon_serves_read_only_console_dashboard(tmp_path: Path) -> None:
    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir()
    config_path = tmp_path / 'config.yml'
    config_path.write_text(
        '\n'.join(
            [
                'plugins:',
                '  - call_baxter.plugins.system',
                f'rules_dir: {rules_dir}',
                'schedules: []',
            ]
        ),
        encoding='utf-8',
    )
    app = create_app(str(config_path), str(tmp_path / 'cb.db'))
    client = TestClient(app)

    response = client.get('/ui')

    assert response.status_code == 200
    assert response.headers['content-type'].startswith('text/html')
    html = response.text
    assert 'Baxter Console' in html
    for section in ['Health', 'Plugins', 'Rules', 'Events', 'Actions', 'Pollers', 'Schedules']:
        assert section in html
    assert 'call_baxter.plugins.system' in html
    assert 'system.heartbeat' in html
