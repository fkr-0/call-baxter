import json
from pathlib import Path
import time
from types import ModuleType, SimpleNamespace
import sys

import httpx
import pytest
from fastapi.testclient import TestClient

import call_baxter.plugin_loader as plugin_loader
from call_baxter.client import HttpRuntimeClient, build_client, load_payload_file
from call_baxter.config import PluginSpec, RuntimeFileConfig
from call_baxter.daemon.app import _uvicorn_kwargs, create_app
from call_baxter.models import ActionInvocation, EventEnvelope
from call_baxter.plugin_loader import load_plugins
from call_baxter.registry import Registry
from call_baxter.runtime import RuntimeApp


def test_runtime_file_config_expands_env_variables(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv('TGCLI_BOT_TOKEN', '123:abc')
    monkeypatch.setenv('TG_MEDIA_DIR', str(tmp_path / 'media'))
    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir()
    config_path = tmp_path / 'config.yml'
    config_path.write_text(
        '\n'.join(
            [
                'plugins:',
                '  - module: call_baxter.plugins.telegram',
                '    config:',
                '      bot_token: ${TGCLI_BOT_TOKEN}',
                '      projection_media_base_dir: ${TG_MEDIA_DIR}',
                f'rules_dir: {rules_dir}',
            ]
        ),
        encoding='utf-8',
    )

    cfg = RuntimeFileConfig.load(config_path)

    plugin = cfg.normalized_plugins()[0]
    assert plugin.config['bot_token'] == '123:abc'
    assert plugin.config['projection_media_base_dir'] == str(tmp_path / 'media')


def test_runtime_file_config_can_default_env_expansion_to_empty(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.delenv('WP_REQUIRED_HASHTAG', raising=False)
    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir()
    config_path = tmp_path / 'config.yml'
    config_path.write_text(
        '\n'.join(
            [
                'plugins:',
                '  - module: cb_wordpress_plugin.plugin',
                '    config:',
                '      required_hashtag: ${WP_REQUIRED_HASHTAG:-}',
                f'rules_dir: {rules_dir}',
            ]
        ),
        encoding='utf-8',
    )

    cfg = RuntimeFileConfig.load(config_path)

    plugin = cfg.normalized_plugins()[0]
    assert plugin.config['required_hashtag'] == ''


def test_webhook_route_accepts_raw_payload_without_wrapper(tmp_path: Path) -> None:
    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir()
    config_path = tmp_path / 'config.yml'
    config_path.write_text(
        '\n'.join(
            [
                'plugins:',
                '  - call_baxter.plugins.telegram',
                f'rules_dir: {rules_dir}',
                'schedules: []',
            ]
        ),
        encoding='utf-8',
    )
    app = create_app(str(config_path), str(tmp_path / 'state.db'))
    with TestClient(app) as client:
        resp = client.post(
            '/v1/webhooks/telegram.update',
            json={
                'update_id': 1,
                'message': {
                    'message_id': 99,
                    'date': 1710000000,
                    'text': 'hello',
                    'chat': {'id': 123, 'type': 'private'},
                    'from': {'id': 7, 'is_bot': False, 'first_name': 'Alice'},
                },
            },
        )
        receipt_ref = resp.json()['ref']
        result = client.get(f'/v1/ingress/results/{receipt_ref}')
        for _ in range(50):
            if result.json()['status'] == 'complete':
                break
            time.sleep(0.01)
            result = client.get(f'/v1/ingress/results/{receipt_ref}')

    assert resp.status_code == 200
    assert resp.json()['accepted'] is True
    assert result.json()['status'] == 'complete'
    assert result.json()['result']['ingress_name'] == 'telegram.update'
    assert result.json()['result']['emitted_refs']


def test_uvicorn_kwargs_prefer_unix_socket() -> None:
    kwargs = _uvicorn_kwargs(host='127.0.0.1', port=8943, uds='/srv/run/cb.sock')

    assert kwargs == {'uds': '/srv/run/cb.sock'}


def test_http_runtime_client_uses_unix_socket_transport() -> None:
    client = HttpRuntimeClient('http+unix:///srv/run/cb.sock')

    assert client.base_url == 'http://call-baxter'
    assert client.transport_socket_path == '/srv/run/cb.sock'


def test_load_plugins_passes_config_to_two_arg_register() -> None:
    module = ModuleType("tests.fake_plugin_with_config")
    calls: list[tuple[Registry, dict[str, object]]] = []

    def register(registry: Registry, config: dict[str, object]) -> None:
        calls.append((registry, config))

    module.register = register  # type: ignore[attr-defined]
    sys.modules[module.__name__] = module

    registry = Registry()
    loaded = load_plugins(registry, [PluginSpec(module=module.__name__, config={"enabled": True})])

    assert loaded == [module.__name__]
    assert calls == [(registry, {"enabled": True})]


def test_load_plugins_supports_configless_register() -> None:
    module = ModuleType("tests.fake_plugin_no_config")
    calls: list[Registry] = []

    def register(registry: Registry) -> None:
        calls.append(registry)

    module.register = register  # type: ignore[attr-defined]
    sys.modules[module.__name__] = module

    registry = Registry()
    loaded = load_plugins(registry, [PluginSpec(module=module.__name__)])

    assert loaded == [module.__name__]
    assert calls == [registry]


def test_load_plugins_discovers_entry_points(monkeypatch: pytest.MonkeyPatch) -> None:
    registry = Registry()
    discovered: list[Registry] = []

    def discovered_plugin(arg: Registry) -> None:
        discovered.append(arg)

    class FakeEntryPoints:
        def select(self, *, group: str) -> list[SimpleNamespace]:
            assert group == "call_baxter.plugins"
            return [SimpleNamespace(name="wordpress", load=lambda: discovered_plugin)]

    monkeypatch.setattr(plugin_loader, "entry_points", lambda: FakeEntryPoints())

    loaded = load_plugins(registry, [], discover_entry_points=True)

    assert loaded == ["call_baxter.plugins:wordpress"]
    assert discovered == [registry]


def test_load_plugins_wraps_import_errors() -> None:
    registry = Registry()

    with pytest.raises(ImportError, match="failed to import plugin"):
        load_plugins(registry, [PluginSpec(module="tests.missing_plugin")])


def test_environment_default_uses_shell_colon_dash_semantics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir()
    config_path = tmp_path / 'config.yml'
    config_path.write_text(
        '\n'.join(
            [
                'plugins: []',
                f'rules_dir: {rules_dir}',
                'schedules:',
                '  - name: heartbeat',
                '    poller: system.heartbeat',
                '    interval_seconds: ${EMPTY_INTERVAL:-60}',
            ]
        ),
        encoding='utf-8',
    )
    monkeypatch.setenv('EMPTY_INTERVAL', '')

    config = RuntimeFileConfig.load(config_path)

    assert config.schedules[0].interval_seconds == 60


def test_http_runtime_client_maps_endpoints() -> None:
    seen: list[tuple[str, str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        query = request.url.query.decode() if isinstance(request.url.query, bytes) else request.url.query
        seen.append((request.method, request.url.path, query or None))
        if request.url.path == "/v1/health":
            return httpx.Response(200, json={"ok": True})
        if request.url.path == "/v1/config":
            return httpx.Response(
                200,
                json={
                    "config_path": "/srv/config/call-baxter.yml",
                    "redacted": True,
                    "config": {"plugins": []},
                },
            )
        if request.url.path == "/v1/plugins":
            return httpx.Response(200, json={"items": ["call_baxter.plugins.system"]})
        if request.url.path == "/v1/rules":
            return httpx.Response(200, json={"items": [{"id": "r1"}]})
        if request.url.path == "/v1/context/events":
            return httpx.Response(200, json={"kind": "telegram.message.new"})
        if request.url.path == "/v1/context/actions":
            return httpx.Response(200, json={"kind": "wordpress.create_post"})
        if request.url.path == "/v1/events":
            return httpx.Response(200, json={"items": [{"kind": "telegram.message.new"}]})
        if request.url.path == "/v1/actions":
            return httpx.Response(200, json={"items": [{"kind": "wordpress.create_post"}]})
        if request.url.path == "/v1/policy/outcomes":
            return httpx.Response(
                200,
                json={
                    "items": [{"event_ref": "evt:1", "rule_id": "r1", "outcome": "selected"}],
                    "semantics": {
                        "selected": "policy_admission_only",
                        "action_status": "execution_result",
                    },
                },
            )
        if request.url.path == "/v1/ingress":
            return httpx.Response(200, json={"items": [{"name": "telegram.update"}]})
        if request.url.path == "/v1/ingress/runs":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "ref": "ing:1",
                            "ingress_name": "telegram.update",
                            "payload": {"update_id": 1},
                        }
                    ]
                },
            )
        if request.url.path == "/v1/pollers":
            return httpx.Response(200, json={"items": [{"name": "system.heartbeat"}]})
        if request.url.path == "/v1/schedules":
            return httpx.Response(200, json={"items": [{"name": "heartbeat"}]})
        if request.url.path == "/v1/reload":
            return httpx.Response(200, json={"reloaded": True})
        if request.url.path == "/v1/events/publish":
            payload = json.loads(request.content.decode())
            return httpx.Response(200, json={"event_ref": "evt:1", "payload_kind": payload["kind"]})
        if request.url.path == "/v1/actions/execute":
            payload = json.loads(request.content.decode())
            return httpx.Response(200, json={"action_ref": "act:1", "payload_kind": payload["kind"]})
        if request.url.path == "/v1/policy/events/evt:1/simulate":
            return httpx.Response(
                200,
                json={"event_ref": "evt:1", "simulation": True, "historical_replay": False},
            )
        if request.url.path == "/v1/policy/events/evt:1/replay":
            return httpx.Response(
                200,
                json={
                    "event_ref": "evt:1",
                    "historical_replay": True,
                    "replay_classification": "historical_replay",
                },
            )
        if request.url.path == "/v1/ingress/telegram.update":
            return httpx.Response(200, json={"ingress_name": "telegram.update", "emitted_refs": ["evt:1"]})
        if request.url.path == "/v1/ingress/runs/ing:1/reingest":
            return httpx.Response(200, json={"ingress_name": "telegram.update", "emitted_refs": ["evt:2"]})
        if request.url.path == "/v1/pollers/system.heartbeat/run":
            return httpx.Response(200, json={"poller_name": "system.heartbeat", "emitted_refs": ["evt:2"]})
        if request.url.path == "/v1/schedules/sync":
            return httpx.Response(200, json={"items": [{"name": "heartbeat"}]})
        if request.url.path == "/v1/schedules/run-due":
            return httpx.Response(200, json={"items": [{"name": "heartbeat", "emitted_refs": ["evt:2"]}]})
        raise AssertionError(f"unexpected request: {request.method} {request.url}")

    client = HttpRuntimeClient("http://call-baxter")
    client._http_client = httpx.Client(base_url=client.base_url, transport=httpx.MockTransport(handler))

    event = EventEnvelope.model_validate(
        {
            "source": "telegram",
            "kind": "telegram.message.new",
            "occurred_at": "2026-06-25T00:00:00Z",
            "attrs": {"text": "hello"},
        }
    )
    action = ActionInvocation(kind="wordpress.create_post", args={"title": "T", "content_html": "<p>x</p>"})

    assert client.health() == {"ok": True}
    assert client.config() == {
        "config_path": "/srv/config/call-baxter.yml",
        "redacted": True,
        "config": {"plugins": []},
    }
    assert client.reload() == {"reloaded": True}
    assert client.list_plugins() == ["call_baxter.plugins.system"]
    assert client.list_rules() == [{"id": "r1"}]
    assert client.event_context("telegram.message.new") == {"kind": "telegram.message.new"}
    assert client.action_context("wordpress.create_post") == {"kind": "wordpress.create_post"}
    assert client.list_events("telegram.message.new") == [{"kind": "telegram.message.new"}]
    assert client.list_actions("wordpress.create_post") == [{"kind": "wordpress.create_post"}]
    assert client.list_policy_outcomes(
        event_ref="evt:1", rule_id="r1", outcome="selected", limit=10
    )["items"] == [{"event_ref": "evt:1", "rule_id": "r1", "outcome": "selected"}]
    assert client.simulate_policy("evt:1") == {
        "event_ref": "evt:1",
        "simulation": True,
        "historical_replay": False,
    }
    assert client.replay_policy("evt:1") == {
        "event_ref": "evt:1",
        "historical_replay": True,
        "replay_classification": "historical_replay",
    }
    assert client.publish_event(event) == {"event_ref": "evt:1", "payload_kind": "telegram.message.new"}
    assert client.execute_action(action) == {"action_ref": "act:1", "payload_kind": "wordpress.create_post"}
    assert client.list_ingress() == [{"name": "telegram.update"}]
    assert client.list_ingress_runs(ingress_name="telegram.update", limit=10) == [
        {
            "ref": "ing:1",
            "ingress_name": "telegram.update",
            "payload": {"update_id": 1},
        }
    ]
    assert client.run_ingress("telegram.update", {"update_id": 1}) == {
        "ingress_name": "telegram.update",
        "emitted_refs": ["evt:1"],
    }
    assert client.reingest_ingress("ing:1") == {
        "ingress_name": "telegram.update",
        "emitted_refs": ["evt:2"],
    }
    assert client.list_pollers() == [{"name": "system.heartbeat"}]
    assert client.run_poller("system.heartbeat", {"message": "tick"}) == {
        "poller_name": "system.heartbeat",
        "emitted_refs": ["evt:2"],
    }
    assert client.list_schedules() == [{"name": "heartbeat"}]
    assert client.sync_schedules() == [{"name": "heartbeat"}]
    assert client.run_due_schedules() == [{"name": "heartbeat", "emitted_refs": ["evt:2"]}]

    assert ("GET", "/v1/events", "kind=telegram.message.new") in seen
    assert ("GET", "/v1/actions", "kind=wordpress.create_post") in seen
    assert (
        "GET",
        "/v1/policy/outcomes",
        "limit=10&event_ref=evt%3A1&rule_id=r1&outcome=selected",
    ) in seen
    assert ("POST", "/v1/policy/events/evt:1/simulate", None) in seen
    assert ("POST", "/v1/policy/events/evt:1/replay", None) in seen
    assert ("GET", "/v1/ingress/runs", "limit=10&ingress_name=telegram.update") in seen

    client.close()
    assert client._http_client is None


def test_build_client_returns_http_client_when_daemon_url_is_given(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yml"
    config_path.write_text("plugins: []\nrules_dir: rules.d\n", encoding="utf-8")

    client = build_client(config_path, daemon_url="http://127.0.0.1:8943")

    assert isinstance(client, HttpRuntimeClient)


def test_build_client_returns_local_runtime_client_for_local_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import call_baxter.client as client_module

    config_path = tmp_path / "config.yml"
    rules_dir = tmp_path / "rules.d"
    rules_dir.mkdir()
    config_path.write_text(f"plugins: []\nrules_dir: {rules_dir}\nschedules: []\n", encoding="utf-8")

    captured: dict[str, object] = {}

    def fake_build_runtime(config: RuntimeFileConfig, database_url: str | Path) -> RuntimeApp:
        captured["config"] = config
        captured["database_url"] = database_url
        return object()  # type: ignore[return-value]

    monkeypatch.setattr(client_module, "build_runtime", fake_build_runtime)

    client = build_client(config_path)

    assert captured["database_url"] == tmp_path / "call-baxter.db"
    assert client.runtime is not None


def test_load_payload_file_reads_json_payload(tmp_path: Path) -> None:
    payload_path = tmp_path / "payload.json"
    payload_path.write_text('{"update_id": 1, "message": {"text": "hello"}}', encoding="utf-8")

    assert load_payload_file(payload_path) == {"update_id": 1, "message": {"text": "hello"}}
