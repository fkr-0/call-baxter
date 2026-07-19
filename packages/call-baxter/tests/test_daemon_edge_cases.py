from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from call_baxter.daemon.app import (
    _read_bearer_token,
    _run_config_reload_loop,
    _unwrap_ingress_body,
    _uvicorn_kwargs,
    create_app,
)


def _client(
    tmp_path: Path,
    monkeypatch: Any | None = None,
    ingress_token: str | None = None,
    api_key: str | None = None,
) -> TestClient:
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
    if monkeypatch is not None:
        if ingress_token is None:
            monkeypatch.delenv('CALL_BAXTER_INGRESS_TOKEN', raising=False)
        else:
            monkeypatch.setenv('CALL_BAXTER_INGRESS_TOKEN', ingress_token)
        if api_key is None:
            monkeypatch.delenv('CALL_BAXTER_API_KEY', raising=False)
        else:
            monkeypatch.setenv('CALL_BAXTER_API_KEY', api_key)
    return TestClient(create_app(str(config_path), str(tmp_path / 'cb.db')))


def test_daemon_helpers_parse_bearer_tokens_unwrap_payloads_and_choose_uvicorn_binding() -> None:
    assert _read_bearer_token(None) is None
    assert _read_bearer_token('Basic abc') is None
    assert _read_bearer_token('Bearer  secret-token  ') == 'secret-token'
    assert _read_bearer_token('bearer lower-case-scheme') == 'lower-case-scheme'
    assert _read_bearer_token('BEARER upper-case-scheme') == 'upper-case-scheme'
    assert _read_bearer_token('Bearer ') is None

    assert _unwrap_ingress_body({'payload': {'ok': True}, 'ignored': True}) == {'ok': True}
    assert _unwrap_ingress_body({'payload': 'not-a-dict', 'ok': True}) == {
        'payload': 'not-a-dict',
        'ok': True,
    }

    assert _uvicorn_kwargs(host='127.0.0.1', port=8943, uds=None) == {
        'host': '127.0.0.1',
        'port': 8943,
    }
    assert _uvicorn_kwargs(host='127.0.0.1', port=8943, uds='/tmp/call-baxter.sock') == {
        'uds': '/tmp/call-baxter.sock'
    }


def test_ingress_auth_rejects_missing_or_invalid_bearer_and_accepts_valid_token(
    tmp_path: Path, monkeypatch: Any
) -> None:
    client = _client(tmp_path, monkeypatch, ingress_token='expected-token')
    payload = {
        'payload': {
            'update_id': 1,
            'message': {
                'message_id': 99,
                'date': 1710000000,
                'text': 'hello',
                'chat': {'id': 123, 'type': 'private'},
                'from': {'id': 7, 'is_bot': False, 'first_name': 'Alice'},
            },
        }
    }

    missing = client.post('/v1/ingress/telegram.update', json=payload)
    invalid = client.post(
        '/v1/ingress/telegram.update',
        json=payload,
        headers={'Authorization': 'Bearer wrong-token'},
    )
    valid = client.post(
        '/v1/ingress/telegram.update',
        json=payload,
        headers={'Authorization': 'Bearer expected-token'},
    )

    assert missing.status_code == 401
    assert invalid.status_code == 403
    assert valid.status_code == 200
    assert valid.json()['emitted_refs']


def test_non_ingress_v1_routes_require_api_key_when_configured(
    tmp_path: Path, monkeypatch: Any
) -> None:
    client = _client(tmp_path, monkeypatch, api_key='admin-token')

    missing = client.get('/v1/plugins')
    invalid = client.get('/v1/plugins', headers={'Authorization': 'Bearer wrong-token'})
    valid = client.get('/v1/plugins', headers={'Authorization': 'Bearer admin-token'})

    assert missing.status_code == 401
    assert missing.json()['detail'] == 'Missing bearer token'
    assert invalid.status_code == 403
    assert invalid.json()['detail'] == 'Invalid token'
    assert valid.status_code == 200


def test_ui_routes_require_admin_api_key_when_configured(
    tmp_path: Path, monkeypatch: Any
) -> None:
    client = _client(tmp_path, monkeypatch, api_key='admin-token')

    missing = client.get('/ui')
    invalid = client.get('/ui/rules', headers={'Authorization': 'Bearer wrong-token'})
    valid = client.get('/ui', headers={'Authorization': 'bearer admin-token'})

    assert missing.status_code == 401
    assert invalid.status_code == 403
    assert valid.status_code == 200


def test_ingress_routes_keep_separate_ingress_token_when_api_key_is_configured(
    tmp_path: Path, monkeypatch: Any
) -> None:
    client = _client(
        tmp_path,
        monkeypatch,
        ingress_token='webhook-token',
        api_key='admin-token',
    )

    response = client.post(
        '/v1/ingress/unknown.ingress',
        json={},
        headers={'Authorization': 'Bearer webhook-token'},
    )

    assert response.status_code == 400
    assert response.json()['detail'] == "'unknown ingress: unknown.ingress'"


def test_daemon_returns_not_found_for_unknown_ui_rule_and_draft(tmp_path: Path, monkeypatch: Any) -> None:
    client = _client(tmp_path, monkeypatch)

    rule_response = client.get('/ui/rules/unknown-rule')
    draft_response = client.get('/ui/rules/drafts/unknown-draft')

    assert rule_response.status_code == 404
    assert draft_response.status_code == 404


def test_reload_errors_are_reported_as_http_500(tmp_path: Path, monkeypatch: Any) -> None:
    client = _client(tmp_path, monkeypatch)

    class BrokenRuntime:
        def reload(self) -> dict[str, Any]:
            raise RuntimeError('boom')

    client.app.state.runtime = BrokenRuntime()

    response = client.post('/v1/reload')

    assert response.status_code == 500
    assert response.json()['detail'] == 'reload failed: boom'


def test_daemon_reports_unknown_runtime_contracts_as_bad_requests(
    tmp_path: Path, monkeypatch: Any
) -> None:
    client = _client(tmp_path, monkeypatch)

    event_response = client.post(
        '/v1/events/publish',
        json={
            'source': 'test',
            'kind': 'unknown.event',
            'occurred_at': '2026-01-02T00:00:00+00:00',
            'attrs': {},
        },
    )
    action_response = client.post(
        '/v1/actions/execute',
        json={'kind': 'unknown.action', 'args': {}},
    )
    ingress_response = client.post('/v1/ingress/unknown.ingress', json={})
    webhook_response = client.post('/v1/webhooks/unknown.ingress', json={})
    poller_response = client.post('/v1/pollers/unknown.poller/run', json={'config': {}})
    poll_alias_response = client.post('/v1/poll/unknown.poller', json={'config': {}})

    assert event_response.status_code == 400
    assert action_response.status_code == 400
    assert ingress_response.status_code == 400
    assert webhook_response.status_code == 400
    assert poller_response.status_code == 400
    assert poll_alias_response.status_code == 400


def test_config_reload_loop_reloads_once_after_file_change(tmp_path: Path) -> None:
    config_path = tmp_path / 'config.yml'
    config_path.write_text('plugins: []\n', encoding='utf-8')

    class ReloadRuntime:
        def __init__(self) -> None:
            self.reloaded = asyncio.Event()
            self.calls = 0

        def reload(self) -> dict[str, bool]:
            self.calls += 1
            self.reloaded.set()
            return {'reloaded': True}

    async def scenario() -> None:
        runtime = ReloadRuntime()
        stop_event = asyncio.Event()
        task = asyncio.create_task(
            _run_config_reload_loop(
                runtime,  # type: ignore[arg-type]
                config_path=config_path,
                interval_seconds=0.01,
                stop_event=stop_event,
            )
        )
        await asyncio.sleep(0.03)
        config_path.write_text('plugins: []\nschedules: []\n', encoding='utf-8')
        await asyncio.wait_for(runtime.reloaded.wait(), timeout=1)
        stop_event.set()
        await task
        assert runtime.calls == 1

    asyncio.run(scenario())
