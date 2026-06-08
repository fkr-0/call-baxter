# Plugin DSL and New Plugins Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a decorator-based plugin DSL (`PluginBuilder`) that eliminates boilerplate, then implement CalDAV, MQTT, Zrok, Docker, and HTTP-polling plugins using it.

**Architecture:** A new `dsl.py` module provides `PluginBuilder` — a module-level object that collects `@plugin.event`, `@plugin.action`, `@plugin.poller`, and `@plugin.ingress` decorated functions, then wires them all into the `Registry` via `plugin.register_all(registry, config)`. Config injection is automatic: action executors whose first param is named `plugin_config` receive the plugin-level config dict via `functools.partial` at registration time. Existing plugins (`system`, `telegram`) are left unchanged (they remain valid); new plugins use the DSL.

**Tech Stack:** Python 3.11+, pydantic, `caldav` (optional), `aiomqtt` (optional), `docker` SDK (optional), `httpx` (already a dep), `subprocess` for zrok.

---

## File Map

| File | Action | Purpose |
|------|--------|---------|
| `src/call_baxter/dsl.py` | **Create** | `PluginBuilder` class, `_parse_fields` helper |
| `src/call_baxter/plugins/caldav.py` | **Create** | CalDAV poller (upcoming + starting_soon) + add/complete actions |
| `src/call_baxter/plugins/mqtt.py` | **Create** | MQTT publish action + subscribe poller |
| `src/call_baxter/plugins/zrok.py` | **Create** | Generic zrok CLI wrapper action |
| `src/call_baxter/plugins/docker_watch.py` | **Create** | Docker container state poller + restart action |
| `src/call_baxter/plugins/http_poll.py` | **Create** | HTTP health-check poller with ok/failed events |
| `tests/test_dsl.py` | **Create** | Unit tests for `PluginBuilder` |
| `tests/test_plugin_caldav.py` | **Create** | CalDAV plugin tests (in-memory caldav stub) |
| `tests/test_plugin_mqtt.py` | **Create** | MQTT plugin tests (mock aiomqtt) |
| `tests/test_plugin_zrok.py` | **Create** | Zrok plugin tests (mock subprocess) |
| `tests/test_plugin_docker_watch.py` | **Create** | Docker plugin tests (mock docker SDK) |
| `tests/test_plugin_http_poll.py` | **Create** | HTTP poll plugin tests (mock httpx) |

---

## Task 1: `dsl.py` — PluginBuilder core

**Files:**
- Create: `src/call_baxter/dsl.py`
- Create: `tests/test_dsl.py`

- [ ] **Step 1: Write failing tests for `PluginBuilder`**

```python
# tests/test_dsl.py
from __future__ import annotations
import pytest
from call_baxter.dsl import PluginBuilder
from call_baxter.registry import Registry
from call_baxter.models import ActionInvocation, ActionResult, EventEnvelope
from datetime import datetime, timezone


def _make_registry() -> Registry:
    return Registry()


def test_plugin_builder_registers_event():
    plugin = PluginBuilder("test")

    @plugin.event("test.thing", description="A thing happened",
                  yields={"ref": "string", "count?": "integer"})
    def _(): pass

    r = _make_registry()
    plugin.register_all(r, {})

    assert "test.thing" in r.event_definitions
    defn = r.event_definitions["test.thing"]
    assert defn.description == "A thing happened"
    req_names = [f.name for f in defn.yields.required]
    opt_names = [f.name for f in defn.yields.optional]
    assert "ref" in req_names
    assert "count" in opt_names


def test_plugin_builder_registers_action_without_config():
    plugin = PluginBuilder("test")

    @plugin.action("test.do", description="Do something",
                   expects={"message": "string"})
    def do_thing(action: ActionInvocation, _runtime) -> ActionResult:
        return ActionResult(ok=True, code="done", outputs={"echo": action.args["message"]})

    r = _make_registry()
    plugin.register_all(r, {})

    assert "test.do" in r.action_definitions
    assert "test.do" in r.action_executors


def test_plugin_builder_injects_plugin_config_into_action():
    plugin = PluginBuilder("test")

    @plugin.action("test.cfg", description="Needs config",
                   expects={"key": "string"})
    def needs_cfg(plugin_config: dict, action: ActionInvocation, _runtime) -> ActionResult:
        return ActionResult(ok=True, code="ok", outputs={"token": plugin_config.get("token")})

    r = _make_registry()
    plugin.register_all(r, {"token": "secret"})

    executor = r.action_executors["test.cfg"]
    inv = ActionInvocation(kind="test.cfg", args={"key": "x"})
    result = executor(inv, None)
    assert result.outputs["token"] == "secret"


def test_plugin_builder_registers_poller():
    plugin = PluginBuilder("test")

    @plugin.poller("test.tick", description="Emit ticks")
    def poll(config: dict) -> list[EventEnvelope]:
        return [EventEnvelope(source="test", kind="test.heartbeat",
                              occurred_at=datetime.now(timezone.utc), attrs={})]

    r = _make_registry()
    plugin.register_all(r, {})

    assert "test.tick" in r.poller_definitions
    assert "test.tick" in r.poller_handlers


def test_plugin_builder_registers_ingress():
    plugin = PluginBuilder("test")

    @plugin.ingress("test.webhook", description="Handle webhook")
    def handle(payload: dict) -> list[EventEnvelope]:
        return []

    r = _make_registry()
    plugin.register_all(r, {})

    assert "test.webhook" in r.ingress_definitions
    assert "test.webhook" in r.ingress_handlers


def test_field_shorthand_types():
    """? suffix on key = optional, no suffix = required."""
    plugin = PluginBuilder("test")

    @plugin.event("test.typed", description="Typed fields",
                  yields={"a": "string", "b?": "integer", "c": "datetime"})
    def _(): pass

    r = _make_registry()
    plugin.register_all(r, {})

    defn = r.event_definitions["test.typed"]
    req = {f.name: f.type for f in defn.yields.required}
    opt = {f.name: f.type for f in defn.yields.optional}
    assert req == {"a": "string", "c": "datetime"}
    assert opt == {"b": "integer"}
```

- [ ] **Step 2: Run tests to confirm they fail**

```bash
cd /home/user/work/code/call-baxter/packages/call-baxter
uv run pytest tests/test_dsl.py -v 2>&1 | head -30
```

Expected: `ModuleNotFoundError: No module named 'call_baxter.dsl'`

- [ ] **Step 3: Implement `src/call_baxter/dsl.py`**

```python
# src/call_baxter/dsl.py
from __future__ import annotations

import functools
import inspect
from collections.abc import Callable
from typing import Any

from .context import ContextFieldSpec, ContextSpec
from .models import ActionDefinition, ActionInvocation, ActionResult, EventDefinition, EventEnvelope, IngressDefinition, PollerDefinition
from .registry import Registry


def _parse_fields(spec: dict[str, str]) -> ContextSpec:
    """Convert a shorthand dict to ContextSpec.

    Keys ending in '?' are optional; all others are required.
    Values are the PrimitiveType string (e.g. 'string', 'integer').
    """
    required: list[ContextFieldSpec] = []
    optional: list[ContextFieldSpec] = []
    for raw_key, type_str in spec.items():
        is_optional = raw_key.endswith("?")
        name = raw_key.rstrip("?")
        field = ContextFieldSpec(name=name, type=type_str, description=name.replace("_", " "))
        if is_optional:
            optional.append(field)
        else:
            required.append(field)
    return ContextSpec(required=required, optional=optional)


class PluginBuilder:
    """Collects decorated plugin pieces and wires them into a Registry.

    Usage::

        plugin = PluginBuilder("myplugin")

        @plugin.event("myplugin.thing", description="...", yields={"ref": "string"})
        def _(): pass

        @plugin.action("myplugin.do", description="...", expects={"msg": "string"})
        def do_thing(action, runtime): ...

        def register(registry, config=None):
            plugin.register_all(registry, config)
    """

    def __init__(self, name: str) -> None:
        self._name = name
        self._events: list[tuple[EventDefinition, Any]] = []
        self._actions: list[tuple[ActionDefinition, Callable]] = []
        self._pollers: list[tuple[PollerDefinition, Callable]] = []
        self._ingress: list[tuple[IngressDefinition, Callable]] = []

    def event(
        self,
        kind: str,
        *,
        description: str,
        yields: dict[str, str] | None = None,
    ) -> Callable:
        """Declare an event type. The decorated function is a no-op stub."""
        def decorator(fn: Callable) -> Callable:
            defn = EventDefinition(
                kind=kind,
                description=description,
                yields=_parse_fields(yields or {}),
            )
            self._events.append((defn, fn))
            return fn
        return decorator

    def action(
        self,
        kind: str,
        *,
        description: str,
        expects: dict[str, str] | None = None,
    ) -> Callable:
        """Declare an action type. The decorated function is the executor.

        If the executor's first parameter is named ``plugin_config``, the
        builder will inject the plugin-level config dict at registration time
        via ``functools.partial``.
        """
        def decorator(fn: Callable) -> Callable:
            defn = ActionDefinition(
                kind=kind,
                description=description,
                expects=_parse_fields(expects or {}),
            )
            self._actions.append((defn, fn))
            return fn
        return decorator

    def poller(self, name: str, *, description: str) -> Callable:
        """Declare a poller. The decorated function has signature
        ``(config: dict) -> list[EventEnvelope]``."""
        def decorator(fn: Callable) -> Callable:
            defn = PollerDefinition(name=name, description=description)
            self._pollers.append((defn, fn))
            return fn
        return decorator

    def ingress(self, name: str, *, description: str) -> Callable:
        """Declare an ingress handler. Signature:
        ``(payload: dict) -> list[EventEnvelope]``."""
        def decorator(fn: Callable) -> Callable:
            defn = IngressDefinition(name=name, description=description)
            self._ingress.append((defn, fn))
            return fn
        return decorator

    def register_all(self, registry: Registry, config: dict[str, Any] | None = None) -> None:
        """Wire all collected pieces into *registry* with the given config."""
        cfg = config or {}
        for defn, _ in self._events:
            registry.add_event_type(defn)
        for defn, fn in self._actions:
            executor = _maybe_inject_config(fn, cfg)
            registry.add_action_type(defn, executor=executor)
        for defn, fn in self._pollers:
            registry.add_poller(defn, fn)
        for defn, fn in self._ingress:
            registry.add_ingress(defn, fn)


def _maybe_inject_config(fn: Callable, config: dict[str, Any]) -> Callable:
    """If fn's first parameter is named 'plugin_config', partial-apply config."""
    params = list(inspect.signature(fn).parameters)
    if params and params[0] == "plugin_config":
        return functools.partial(fn, config)
    return fn
```

- [ ] **Step 4: Run tests to confirm they pass**

```bash
cd /home/user/work/code/call-baxter/packages/call-baxter
uv run pytest tests/test_dsl.py -v
```

Expected: 6 tests pass.

- [ ] **Step 5: Commit**

```bash
cd /home/user/work/code/call-baxter/packages/call-baxter
git add src/call_baxter/dsl.py tests/test_dsl.py
git commit -m "feat: add PluginBuilder decorator-based DSL"
```

---

## Task 2: HTTP polling plugin

**Files:**
- Create: `src/call_baxter/plugins/http_poll.py`
- Create: `tests/test_plugin_http_poll.py`

This plugin uses `httpx` (already a project dependency) to poll an HTTP endpoint and emits `http.check.ok` or `http.check.failed` events. The `http.request` action sends an arbitrary HTTP request and returns the response.

- [ ] **Step 1: Write failing tests**

```python
# tests/test_plugin_http_poll.py
from __future__ import annotations
import pytest
from unittest.mock import MagicMock, patch
from call_baxter.registry import Registry
from call_baxter.models import ActionInvocation


def _load(config=None):
    from call_baxter.plugins import http_poll
    r = Registry()
    http_poll.register(r, config or {})
    return r


def test_events_registered():
    r = _load()
    assert "http.check.ok" in r.event_definitions
    assert "http.check.failed" in r.event_definitions


def test_poller_registered():
    r = _load()
    assert "http.check" in r.poller_definitions


def test_action_registered():
    r = _load()
    assert "http.request" in r.action_definitions


def test_poll_ok(monkeypatch):
    r = _load()
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.text = "OK"
    mock_resp.elapsed.total_seconds.return_value = 0.05

    with patch("httpx.get", return_value=mock_resp):
        events = r.poller_handlers["http.check"]({"url": "http://example.com/health"})

    assert len(events) == 1
    assert events[0].kind == "http.check.ok"
    assert events[0].attrs["url"] == "http://example.com/health"
    assert events[0].attrs["status_code"] == 200


def test_poll_failed_status(monkeypatch):
    r = _load()
    mock_resp = MagicMock()
    mock_resp.status_code = 503
    mock_resp.text = "Service Unavailable"
    mock_resp.elapsed.total_seconds.return_value = 0.1

    with patch("httpx.get", return_value=mock_resp):
        events = r.poller_handlers["http.check"](
            {"url": "http://example.com/health", "expect_status": 200}
        )

    assert len(events) == 1
    assert events[0].kind == "http.check.failed"
    assert events[0].attrs["status_code"] == 503
    assert "reason" in events[0].attrs


def test_poll_connection_error():
    r = _load()
    import httpx
    with patch("httpx.get", side_effect=httpx.ConnectError("refused")):
        events = r.poller_handlers["http.check"]({"url": "http://down.example.com"})

    assert events[0].kind == "http.check.failed"
    assert "refused" in events[0].attrs["reason"]


def test_action_http_request(monkeypatch):
    r = _load()
    mock_resp = MagicMock()
    mock_resp.status_code = 201
    mock_resp.text = '{"id": 1}'
    mock_resp.headers = {"content-type": "application/json"}

    with patch("httpx.request", return_value=mock_resp):
        inv = ActionInvocation(kind="http.request",
                               args={"method": "POST", "url": "http://api.example.com/items",
                                     "body": '{"name":"x"}'})
        result = r.action_executors["http.request"](inv, None)

    assert result.ok
    assert result.outputs["status_code"] == 201
```

- [ ] **Step 2: Run tests to confirm they fail**

```bash
cd /home/user/work/code/call-baxter/packages/call-baxter
uv run pytest tests/test_plugin_http_poll.py -v 2>&1 | head -20
```

Expected: `ModuleNotFoundError` or `ImportError`.

- [ ] **Step 3: Implement `src/call_baxter/plugins/http_poll.py`**

```python
# src/call_baxter/plugins/http_poll.py
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import httpx

from ..dsl import PluginBuilder
from ..models import ActionInvocation, ActionResult, EventEnvelope
from ..registry import Registry

plugin = PluginBuilder("http")


@plugin.event("http.check.ok", description="HTTP health check succeeded",
               yields={"url": "string", "status_code": "integer", "elapsed_ms": "number"})
def _(): pass


@plugin.event("http.check.failed", description="HTTP health check failed",
               yields={"url": "string", "reason": "string", "status_code?": "integer"})
def _(): pass  # noqa: F811


@plugin.action("http.request", description="Send an HTTP request and return the response",
               expects={"method": "string", "url": "string", "body?": "string",
                        "headers?": "object", "timeout?": "number"})
def http_request(action: ActionInvocation, _runtime) -> ActionResult:
    args = action.args
    resp = httpx.request(
        method=str(args["method"]).upper(),
        url=str(args["url"]),
        content=str(args["body"]).encode() if args.get("body") else None,
        headers=dict(args["headers"]) if args.get("headers") else None,
        timeout=float(args.get("timeout", 10.0)),
    )
    return ActionResult(
        ok=True,
        code="http.request",
        outputs={
            "status_code": resp.status_code,
            "body": resp.text,
            "headers": dict(resp.headers),
        },
    )


@plugin.poller("http.check", description="Poll an HTTP endpoint and emit ok/failed events")
def poll_http(config: dict[str, Any]) -> list[EventEnvelope]:
    url = str(config["url"])
    expect_status = int(config.get("expect_status", 200))
    timeout = float(config.get("timeout", 10.0))
    source = str(config.get("source", "http"))
    now = datetime.now(timezone.utc)

    try:
        resp = httpx.get(url, timeout=timeout)
        elapsed_ms = resp.elapsed.total_seconds() * 1000
        if resp.status_code == expect_status:
            return [EventEnvelope(
                source=source, kind="http.check.ok", occurred_at=now,
                attrs={"url": url, "status_code": resp.status_code, "elapsed_ms": elapsed_ms},
            )]
        return [EventEnvelope(
            source=source, kind="http.check.failed", occurred_at=now,
            attrs={"url": url, "status_code": resp.status_code,
                   "reason": f"unexpected status {resp.status_code}"},
        )]
    except httpx.HTTPError as exc:
        return [EventEnvelope(
            source=source, kind="http.check.failed", occurred_at=now,
            attrs={"url": url, "reason": str(exc)},
        )]


def register(registry: Registry, config: dict[str, Any] | None = None) -> None:
    plugin.register_all(registry, config)
```

- [ ] **Step 4: Run tests**

```bash
cd /home/user/work/code/call-baxter/packages/call-baxter
uv run pytest tests/test_plugin_http_poll.py -v
```

Expected: all pass.

- [ ] **Step 5: Commit**

```bash
cd /home/user/work/code/call-baxter/packages/call-baxter
git add src/call_baxter/plugins/http_poll.py tests/test_plugin_http_poll.py
git commit -m "feat: add http_poll plugin (health check poller + http.request action)"
```

---

## Task 3: Zrok plugin

**Files:**
- Create: `src/call_baxter/plugins/zrok.py`
- Create: `tests/test_plugin_zrok.py`

Wraps the `zrok` CLI via subprocess. The `zrok.run` action executes any zrok subcommand and returns stdout/stderr/exit-code.

- [ ] **Step 1: Write failing tests**

```python
# tests/test_plugin_zrok.py
from __future__ import annotations
import subprocess
from unittest.mock import patch, MagicMock
from call_baxter.registry import Registry
from call_baxter.models import ActionInvocation


def _load(config=None):
    from call_baxter.plugins import zrok
    r = Registry()
    zrok.register(r, config or {})
    return r


def test_action_registered():
    r = _load()
    assert "zrok.run" in r.action_definitions


def test_run_success():
    r = _load()
    mock_result = MagicMock()
    mock_result.returncode = 0
    mock_result.stdout = "tunnel started at https://abc.zrok.io\n"
    mock_result.stderr = ""

    with patch("subprocess.run", return_value=mock_result) as mock_sub:
        inv = ActionInvocation(kind="zrok.run",
                               args={"args": ["share", "public", "http://localhost:8080"]})
        result = r.action_executors["zrok.run"](inv, None)

    assert result.ok
    assert result.outputs["returncode"] == 0
    assert "tunnel" in result.outputs["stdout"]
    called_cmd = mock_sub.call_args[0][0]
    assert called_cmd[0] == "zrok"
    assert "share" in called_cmd


def test_run_failure():
    r = _load()
    mock_result = MagicMock()
    mock_result.returncode = 1
    mock_result.stdout = ""
    mock_result.stderr = "error: not logged in\n"

    with patch("subprocess.run", return_value=mock_result):
        inv = ActionInvocation(kind="zrok.run", args={"args": ["status"]})
        result = r.action_executors["zrok.run"](inv, None)

    assert not result.ok
    assert result.outputs["returncode"] == 1
    assert "not logged in" in result.outputs["stderr"]


def test_zrok_binary_override():
    """plugin_config can override the zrok binary path."""
    from call_baxter.plugins import zrok
    r = Registry()
    zrok.register(r, {"zrok_bin": "/usr/local/bin/zrok"})

    mock_result = MagicMock(returncode=0, stdout="ok", stderr="")
    with patch("subprocess.run", return_value=mock_result) as mock_sub:
        inv = ActionInvocation(kind="zrok.run", args={"args": ["version"]})
        r.action_executors["zrok.run"](inv, None)

    assert mock_sub.call_args[0][0][0] == "/usr/local/bin/zrok"


def test_subprocess_exception():
    r = _load()
    with patch("subprocess.run", side_effect=FileNotFoundError("zrok not found")):
        inv = ActionInvocation(kind="zrok.run", args={"args": ["version"]})
        result = r.action_executors["zrok.run"](inv, None)

    assert not result.ok
    assert "zrok not found" in result.message
```

- [ ] **Step 2: Run tests to confirm they fail**

```bash
cd /home/user/work/code/call-baxter/packages/call-baxter
uv run pytest tests/test_plugin_zrok.py -v 2>&1 | head -20
```

- [ ] **Step 3: Implement `src/call_baxter/plugins/zrok.py`**

```python
# src/call_baxter/plugins/zrok.py
from __future__ import annotations

import subprocess
from typing import Any

from ..dsl import PluginBuilder
from ..models import ActionInvocation, ActionResult
from ..registry import Registry

plugin = PluginBuilder("zrok")


@plugin.action(
    "zrok.run",
    description="Run an arbitrary zrok CLI subcommand and return stdout/stderr/exit-code",
    expects={"args": "array", "timeout?": "number"},
)
def zrok_run(plugin_config: dict, action: ActionInvocation, _runtime) -> ActionResult:
    zrok_bin = str(plugin_config.get("zrok_bin", "zrok"))
    sub_args = list(action.args["args"])
    timeout = float(action.args.get("timeout", plugin_config.get("timeout", 30.0)))
    cmd = [zrok_bin, *sub_args]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except Exception as exc:
        return ActionResult(ok=False, code="zrok.run.error", message=str(exc),
                            outputs={"cmd": cmd})
    ok = proc.returncode == 0
    return ActionResult(
        ok=ok,
        code="zrok.run",
        message=proc.stderr.strip() if not ok else None,
        outputs={"returncode": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr, "cmd": cmd},
    )


def register(registry: Registry, config: dict[str, Any] | None = None) -> None:
    plugin.register_all(registry, config)
```

- [ ] **Step 4: Run tests**

```bash
cd /home/user/work/code/call-baxter/packages/call-baxter
uv run pytest tests/test_plugin_zrok.py -v
```

Expected: all pass.

- [ ] **Step 5: Commit**

```bash
cd /home/user/work/code/call-baxter/packages/call-baxter
git add src/call_baxter/plugins/zrok.py tests/test_plugin_zrok.py
git commit -m "feat: add zrok plugin (generic CLI wrapper action)"
```

---

## Task 4: Docker watching plugin

**Files:**
- Create: `src/call_baxter/plugins/docker_watch.py`
- Create: `tests/test_plugin_docker_watch.py`

Polls Docker container states using the `docker` Python SDK. Emits `docker.container.up`/`docker.container.down` events when a container's running state changes from the last poll. The `docker.restart` action restarts a named container.

The plugin keeps last-seen state inside the poller config dict under key `_state` (a mutable dict) — no persistent store needed.

- [ ] **Step 1: Write failing tests**

```python
# tests/test_plugin_docker_watch.py
from __future__ import annotations
from unittest.mock import MagicMock, patch
from call_baxter.registry import Registry
from call_baxter.models import ActionInvocation


def _load(config=None):
    from call_baxter.plugins import docker_watch
    r = Registry()
    docker_watch.register(r, config or {})
    return r


def _make_container(name: str, running: bool) -> MagicMock:
    c = MagicMock()
    c.name = name
    c.id = f"id_{name}"
    c.status = "running" if running else "exited"
    attrs = {"State": {"Running": running, "Status": c.status}}
    c.attrs = attrs
    return c


def test_events_and_poller_registered():
    r = _load()
    assert "docker.container.up" in r.event_definitions
    assert "docker.container.down" in r.event_definitions
    assert "docker.containers" in r.poller_definitions
    assert "docker.restart" in r.action_definitions


def test_poll_detects_container_going_down():
    r = _load()
    mock_client = MagicMock()
    # first call: container running
    c_running = _make_container("myapp", True)
    # second call: container stopped
    c_stopped = _make_container("myapp", False)

    call_count = 0
    def list_side_effect(**kwargs):
        nonlocal call_count
        call_count += 1
        return [c_running] if call_count == 1 else [c_stopped]

    mock_client.containers.list.side_effect = list_side_effect

    with patch("docker.from_env", return_value=mock_client):
        state = {}
        events1 = r.poller_handlers["docker.containers"]({"_state": state})
        events2 = r.poller_handlers["docker.containers"]({"_state": state})

    # First poll: newly seen running container → docker.container.up
    assert any(e.kind == "docker.container.up" and e.attrs["name"] == "myapp" for e in events1)
    # Second poll: container stopped → docker.container.down
    assert any(e.kind == "docker.container.down" and e.attrs["name"] == "myapp" for e in events2)


def test_poll_detects_new_running_container():
    r = _load()
    mock_client = MagicMock()
    mock_client.containers.list.return_value = [_make_container("newapp", True)]

    with patch("docker.from_env", return_value=mock_client):
        state = {}
        events = r.poller_handlers["docker.containers"]({"_state": state})

    assert events[0].kind == "docker.container.up"
    assert events[0].attrs["name"] == "newapp"


def test_poll_no_change_emits_nothing():
    r = _load()
    mock_client = MagicMock()
    mock_client.containers.list.return_value = [_make_container("stable", True)]

    with patch("docker.from_env", return_value=mock_client):
        state = {}
        r.poller_handlers["docker.containers"]({"_state": state})
        events = r.poller_handlers["docker.containers"]({"_state": state})

    assert events == []


def test_action_restart():
    r = _load()
    mock_client = MagicMock()
    mock_container = MagicMock()
    mock_client.containers.get.return_value = mock_container

    with patch("docker.from_env", return_value=mock_client):
        inv = ActionInvocation(kind="docker.restart", args={"name": "myapp"})
        result = r.action_executors["docker.restart"](inv, None)

    mock_container.restart.assert_called_once()
    assert result.ok
    assert result.outputs["name"] == "myapp"


def test_docker_unavailable_returns_failed_event():
    r = _load()
    import docker
    with patch("docker.from_env", side_effect=docker.errors.DockerException("daemon not running")):
        events = r.poller_handlers["docker.containers"]({"_state": {}, "url": "http://localhost"})

    assert events[0].kind == "docker.container.down"
    assert "daemon" in events[0].attrs.get("reason", "").lower() or not events
```

- [ ] **Step 2: Run tests to confirm they fail**

```bash
cd /home/user/work/code/call-baxter/packages/call-baxter
uv run pytest tests/test_plugin_docker_watch.py -v 2>&1 | head -20
```

- [ ] **Step 3: Implement `src/call_baxter/plugins/docker_watch.py`**

```python
# src/call_baxter/plugins/docker_watch.py
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from ..dsl import PluginBuilder
from ..models import ActionInvocation, ActionResult, EventEnvelope
from ..registry import Registry

plugin = PluginBuilder("docker")


@plugin.event("docker.container.up",
              description="A Docker container transitioned to running state",
              yields={"name": "string", "container_id": "string", "status": "string"})
def _(): pass


@plugin.event("docker.container.down",
              description="A Docker container transitioned to a non-running state",
              yields={"name": "string", "container_id?": "string",
                      "status?": "string", "reason?": "string"})
def _(): pass  # noqa: F811


@plugin.action("docker.restart",
               description="Restart a Docker container by name or id",
               expects={"name": "string", "timeout?": "integer"})
def docker_restart(action: ActionInvocation, _runtime) -> ActionResult:
    import docker
    client = docker.from_env()
    name = str(action.args["name"])
    timeout = int(action.args.get("timeout", 10))
    container = client.containers.get(name)
    container.restart(timeout=timeout)
    return ActionResult(ok=True, code="docker.restart", outputs={"name": name})


@plugin.poller("docker.containers",
               description="Poll Docker container states and emit up/down events on changes")
def poll_containers(config: dict[str, Any]) -> list[EventEnvelope]:
    import docker
    source = str(config.get("source", "docker"))
    state: dict[str, bool] = config.setdefault("_state", {})
    now = datetime.now(timezone.utc)
    events: list[EventEnvelope] = []

    try:
        client = docker.from_env()
        containers = client.containers.list(all=True)
    except Exception as exc:
        return [EventEnvelope(
            source=source, kind="docker.container.down", occurred_at=now,
            attrs={"name": "docker-daemon", "reason": str(exc)},
        )]

    current: dict[str, tuple[str, bool]] = {}  # name → (id, running)
    for c in containers:
        running = bool(c.attrs.get("State", {}).get("Running", False))
        current[c.name] = (c.id, running)

    for name, (cid, running) in current.items():
        prev = state.get(name)
        if prev is None:
            # newly seen
            kind = "docker.container.up" if running else "docker.container.down"
            events.append(EventEnvelope(
                source=source, kind=kind, occurred_at=now,
                attrs={"name": name, "container_id": cid, "status": "running" if running else "stopped"},
            ))
        elif prev != running:
            # state changed
            kind = "docker.container.up" if running else "docker.container.down"
            events.append(EventEnvelope(
                source=source, kind=kind, occurred_at=now,
                attrs={"name": name, "container_id": cid, "status": "running" if running else "stopped"},
            ))
        state[name] = running

    # remove containers that disappeared
    for name in list(state):
        if name not in current:
            del state[name]

    return events


def register(registry: Registry, config: dict[str, Any] | None = None) -> None:
    plugin.register_all(registry, config)
```

- [ ] **Step 4: Add `docker` to optional deps in `pyproject.toml`**

In `pyproject.toml`, add an optional extras section:

```toml
[project.optional-dependencies]
docker = ["docker>=7.0.0"]
dev = [
  "pytest>=8.3.0",
  "ruff>=0.11.0",
  "mypy>=1.15.0",
  "docker>=7.0.0",
]
```

Install for tests: `uv add --dev docker`

- [ ] **Step 5: Run tests**

```bash
cd /home/user/work/code/call-baxter/packages/call-baxter
uv run pytest tests/test_plugin_docker_watch.py -v
```

Expected: all pass.

- [ ] **Step 6: Commit**

```bash
cd /home/user/work/code/call-baxter/packages/call-baxter
git add src/call_baxter/plugins/docker_watch.py tests/test_plugin_docker_watch.py pyproject.toml
git commit -m "feat: add docker_watch plugin (container state poller + restart action)"
```

---

## Task 5: MQTT plugin

**Files:**
- Create: `src/call_baxter/plugins/mqtt.py`
- Create: `tests/test_plugin_mqtt.py`

Uses `aiomqtt`. Since the current runtime is synchronous, async operations are wrapped with `asyncio.run()`. The `mqtt.subscribe` poller connects, subscribes to a topic, collects messages for a short window (default 1 s), and disconnects. The `mqtt.publish` action publishes a single message.

- [ ] **Step 1: Write failing tests**

```python
# tests/test_plugin_mqtt.py
from __future__ import annotations
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from call_baxter.registry import Registry
from call_baxter.models import ActionInvocation


def _load(config=None):
    from call_baxter.plugins import mqtt
    r = Registry()
    mqtt.register(r, config or {})
    return r


def test_events_and_handlers_registered():
    r = _load()
    assert "mqtt.message.received" in r.event_definitions
    assert "mqtt.subscribe" in r.poller_definitions
    assert "mqtt.publish" in r.action_definitions


def test_poll_receives_messages(monkeypatch):
    """Poller collects messages from aiomqtt and returns events."""
    from call_baxter.plugins import mqtt as mqtt_mod

    async def fake_poll(config):
        from datetime import datetime, timezone
        from call_baxter.models import EventEnvelope
        return [EventEnvelope(
            source="mqtt", kind="mqtt.message.received",
            occurred_at=datetime.now(timezone.utc),
            attrs={"topic": "home/sensor", "payload": "23.5", "qos": 0},
        )]

    monkeypatch.setattr(mqtt_mod, "_async_poll", fake_poll)
    r = _load()
    events = r.poller_handlers["mqtt.subscribe"]({"host": "localhost", "topic": "home/sensor"})
    assert len(events) == 1
    assert events[0].attrs["topic"] == "home/sensor"
    assert events[0].attrs["payload"] == "23.5"


def test_publish_action(monkeypatch):
    from call_baxter.plugins import mqtt as mqtt_mod

    published = {}

    async def fake_publish(config, topic, payload, qos):
        published["topic"] = topic
        published["payload"] = payload

    monkeypatch.setattr(mqtt_mod, "_async_publish", fake_publish)
    r = _load()
    inv = ActionInvocation(kind="mqtt.publish",
                           args={"topic": "home/lamp", "payload": "on"})
    result = r.action_executors["mqtt.publish"](inv, None)
    assert result.ok
    assert published["topic"] == "home/lamp"
    assert published["payload"] == "on"


def test_publish_uses_plugin_config_host(monkeypatch):
    from call_baxter.plugins import mqtt as mqtt_mod

    captured = {}

    async def fake_publish(config, topic, payload, qos):
        captured["host"] = config.get("host")

    monkeypatch.setattr(mqtt_mod, "_async_publish", fake_publish)

    from call_baxter.plugins import mqtt as mqtt_mod2
    r = Registry()
    mqtt_mod2.register(r, {"host": "mqtt.home", "port": 1883})

    inv = ActionInvocation(kind="mqtt.publish", args={"topic": "t", "payload": "v"})
    r.action_executors["mqtt.publish"](inv, None)
    assert captured["host"] == "mqtt.home"
```

- [ ] **Step 2: Run tests to confirm they fail**

```bash
cd /home/user/work/code/call-baxter/packages/call-baxter
uv run pytest tests/test_plugin_mqtt.py -v 2>&1 | head -20
```

- [ ] **Step 3: Add `aiomqtt` as optional dependency**

```toml
# pyproject.toml — add to optional-dependencies:
mqtt = ["aiomqtt>=2.0.0"]
dev = [
  "pytest>=8.3.0",
  "ruff>=0.11.0",
  "mypy>=1.15.0",
  "docker>=7.0.0",
  "aiomqtt>=2.0.0",
]
```

```bash
uv add --dev aiomqtt
```

- [ ] **Step 4: Implement `src/call_baxter/plugins/mqtt.py`**

```python
# src/call_baxter/plugins/mqtt.py
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any

from ..dsl import PluginBuilder
from ..models import ActionInvocation, ActionResult, EventEnvelope
from ..registry import Registry

plugin = PluginBuilder("mqtt")


@plugin.event("mqtt.message.received",
              description="A message arrived on a subscribed MQTT topic",
              yields={"topic": "string", "payload": "string", "qos?": "integer"})
def _(): pass


@plugin.poller("mqtt.subscribe",
               description="Subscribe to an MQTT topic and collect messages for one poll window")
def poll_mqtt(config: dict[str, Any]) -> list[EventEnvelope]:
    return asyncio.run(_async_poll(config))


@plugin.action("mqtt.publish",
               description="Publish a message to an MQTT topic",
               expects={"topic": "string", "payload": "string", "qos?": "integer"})
def mqtt_publish(plugin_config: dict, action: ActionInvocation, _runtime) -> ActionResult:
    topic = str(action.args["topic"])
    payload = str(action.args["payload"])
    qos = int(action.args.get("qos", plugin_config.get("qos", 0)))
    asyncio.run(_async_publish(plugin_config, topic, payload, qos))
    return ActionResult(ok=True, code="mqtt.publish",
                        outputs={"topic": topic, "payload": payload})


async def _async_poll(config: dict[str, Any]) -> list[EventEnvelope]:
    import aiomqtt
    host = str(config.get("host", "localhost"))
    port = int(config.get("port", 1883))
    topic = str(config["topic"])
    window = float(config.get("window_seconds", 1.0))
    source = str(config.get("source", "mqtt"))
    events: list[EventEnvelope] = []

    async with aiomqtt.Client(host, port) as client:
        await client.subscribe(topic)
        try:
            async with asyncio.timeout(window):
                async for message in client.messages:
                    events.append(EventEnvelope(
                        source=source,
                        kind="mqtt.message.received",
                        occurred_at=datetime.now(timezone.utc),
                        attrs={
                            "topic": str(message.topic),
                            "payload": message.payload.decode("utf-8", errors="replace"),
                            "qos": message.qos,
                        },
                    ))
        except TimeoutError:
            pass
    return events


async def _async_publish(config: dict[str, Any], topic: str, payload: str, qos: int) -> None:
    import aiomqtt
    host = str(config.get("host", "localhost"))
    port = int(config.get("port", 1883))
    async with aiomqtt.Client(host, port) as client:
        await client.publish(topic, payload.encode(), qos=qos)


def register(registry: Registry, config: dict[str, Any] | None = None) -> None:
    plugin.register_all(registry, config)
```

- [ ] **Step 5: Run tests**

```bash
cd /home/user/work/code/call-baxter/packages/call-baxter
uv run pytest tests/test_plugin_mqtt.py -v
```

Expected: all pass.

- [ ] **Step 6: Commit**

```bash
cd /home/user/work/code/call-baxter/packages/call-baxter
git add src/call_baxter/plugins/mqtt.py tests/test_plugin_mqtt.py pyproject.toml uv.lock
git commit -m "feat: add mqtt plugin (publish action + subscribe poller via aiomqtt)"
```

---

## Task 6: CalDAV plugin

**Files:**
- Create: `src/call_baxter/plugins/caldav.py`
- Create: `tests/test_plugin_caldav.py`

Bridges to `~/work/code/cdv/` (`caldav_agent_skill`). Uses the `caldav` Python library directly for live connections. The `cdv` `InMemoryBackend` + `MutationService` are used for the `add_event`/`add_todo`/`complete_todo` actions in tests (and can be wired to the live backend in production).

Poller emits:
- `caldav.event.upcoming` — new event discovered in the agenda window (tracked by UID in `config["_seen"]`)
- `caldav.event.starting_soon` — event start is within `soon_minutes` (default 15) of now

Actions:
- `caldav.add_event` — create a calendar event
- `caldav.add_todo` — create a todo
- `caldav.complete_todo` — mark a todo complete (by UID)

The plugin uses `caldav_agent_skill` models for rich typing in tests. For live use, it calls `caldav` library directly.

- [ ] **Step 1: Write failing tests**

```python
# tests/test_plugin_caldav.py
from __future__ import annotations
import sys
from pathlib import Path
# Make cdv importable
CDV_SRC = Path.home() / "work/code/cdv/src"
if CDV_SRC.exists() and str(CDV_SRC) not in sys.path:
    sys.path.insert(0, str(CDV_SRC))

from datetime import datetime, timezone, timedelta
from unittest.mock import MagicMock, patch
import pytest
from call_baxter.registry import Registry
from call_baxter.models import ActionInvocation


def _load(config=None):
    from call_baxter.plugins import caldav as caldav_plugin
    r = Registry()
    caldav_plugin.register(r, config or {})
    return r


def _make_vevent(uid: str, summary: str, start: datetime) -> MagicMock:
    """Fake caldav component object."""
    comp = MagicMock()
    comp.name = "VEVENT"
    vobj = MagicMock()
    vobj.get.side_effect = lambda k, default=None: {
        "uid": uid, "summary": summary, "dtstart": MagicMock(dt=start),
        "dtend": MagicMock(dt=start + timedelta(hours=1)),
    }.get(k, default)
    comp.__iter__ = lambda self: iter([vobj])
    event_wrapper = MagicMock()
    event_wrapper.icalendar_component = vobj
    return event_wrapper


def _make_caldav_client(events: list) -> MagicMock:
    principal = MagicMock()
    calendar = MagicMock()
    calendar.name = "personal"
    calendar.search.return_value = events
    principal.calendars.return_value = [calendar]
    client = MagicMock()
    client.principal.return_value = principal
    return client


def test_events_registered():
    r = _load()
    assert "caldav.event.upcoming" in r.event_definitions
    assert "caldav.event.starting_soon" in r.event_definitions


def test_poller_and_actions_registered():
    r = _load()
    assert "caldav.agenda" in r.poller_definitions
    assert "caldav.add_event" in r.action_definitions
    assert "caldav.add_todo" in r.action_definitions
    assert "caldav.complete_todo" in r.action_definitions


def test_poll_emits_upcoming_for_new_event():
    r = _load({"url": "https://cal.example.com", "username": "u", "password": "p"})
    now = datetime.now(timezone.utc)
    future = now + timedelta(hours=3)
    fake_event = _make_vevent("uid-1", "Team Meeting", future)

    with patch("caldav.DAVClient") as mock_dav:
        mock_dav.return_value.__enter__ = lambda s: _make_caldav_client([fake_event])
        mock_dav.return_value.__exit__ = MagicMock(return_value=False)
        state = {}
        events = r.poller_handlers["caldav.agenda"](
            {"url": "https://cal.example.com", "username": "u", "password": "p", "_seen": state}
        )

    upcoming = [e for e in events if e.kind == "caldav.event.upcoming"]
    assert any(e.attrs.get("uid") == "uid-1" for e in upcoming)


def test_poll_no_duplicate_for_seen_event():
    r = _load()
    now = datetime.now(timezone.utc)
    future = now + timedelta(hours=3)
    fake_event = _make_vevent("uid-2", "Stand-up", future)

    with patch("caldav.DAVClient") as mock_dav:
        mock_dav.return_value.__enter__ = lambda s: _make_caldav_client([fake_event])
        mock_dav.return_value.__exit__ = MagicMock(return_value=False)
        state = {"uid-2"}  # already seen
        events = r.poller_handlers["caldav.agenda"](
            {"url": "https://cal.example.com", "username": "u", "password": "p", "_seen": state}
        )

    assert not any(e.attrs.get("uid") == "uid-2" and e.kind == "caldav.event.upcoming" for e in events)


def test_poll_emits_starting_soon():
    r = _load()
    now = datetime.now(timezone.utc)
    soon = now + timedelta(minutes=10)
    fake_event = _make_vevent("uid-3", "Quick Call", soon)

    with patch("caldav.DAVClient") as mock_dav:
        mock_dav.return_value.__enter__ = lambda s: _make_caldav_client([fake_event])
        mock_dav.return_value.__exit__ = MagicMock(return_value=False)
        state = {"uid-3"}  # already seen as upcoming, but not yet started
        events = r.poller_handlers["caldav.agenda"](
            {"url": "https://cal.example.com", "username": "u", "password": "p",
             "_seen": state, "soon_minutes": 15}
        )

    assert any(e.kind == "caldav.event.starting_soon" and e.attrs.get("uid") == "uid-3" for e in events)
```

- [ ] **Step 2: Run tests to confirm they fail**

```bash
cd /home/user/work/code/call-baxter/packages/call-baxter
uv run pytest tests/test_plugin_caldav.py -v 2>&1 | head -20
```

- [ ] **Step 3: Add `caldav` as optional dependency**

```toml
# pyproject.toml
caldav = ["caldav>=1.3.0"]
dev = [
  "pytest>=8.3.0",
  "ruff>=0.11.0",
  "mypy>=1.15.0",
  "docker>=7.0.0",
  "aiomqtt>=2.0.0",
  "caldav>=1.3.0",
]
```

```bash
uv add --dev caldav
```

- [ ] **Step 4: Implement `src/call_baxter/plugins/caldav.py`**

```python
# src/call_baxter/plugins/caldav.py
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from ..dsl import PluginBuilder
from ..models import ActionInvocation, ActionResult, EventEnvelope
from ..registry import Registry

plugin = PluginBuilder("caldav")


@plugin.event("caldav.event.upcoming",
              description="A new upcoming calendar event was discovered in the agenda window",
              yields={"uid": "string", "summary": "string", "start": "datetime",
                      "calendar?": "string", "end?": "datetime"})
def _(): pass


@plugin.event("caldav.event.starting_soon",
              description="A calendar event starts within the configured soon_minutes window",
              yields={"uid": "string", "summary": "string", "start": "datetime",
                      "minutes_until": "number", "calendar?": "string"})
def _(): pass  # noqa: F811


@plugin.poller("caldav.agenda",
               description="Poll CalDAV for upcoming and soon-starting events")
def poll_agenda(config: dict[str, Any]) -> list[EventEnvelope]:
    url = str(config["url"])
    username = str(config["username"])
    password = str(config["password"])
    days_ahead = int(config.get("days_ahead", 14))
    soon_minutes = float(config.get("soon_minutes", 15.0))
    source = str(config.get("source", "caldav"))
    seen: set[str] = config.setdefault("_seen", set())
    starting_soon_seen: set[str] = config.setdefault("_soon_seen", set())
    now = datetime.now(timezone.utc)
    look_ahead = now + timedelta(days=days_ahead)
    events: list[EventEnvelope] = []

    import caldav
    with caldav.DAVClient(url=url, username=username, password=password) as client:
        principal = client.principal()
        for calendar in principal.calendars():
            cal_name = getattr(calendar, "name", "")
            for item in calendar.search(start=now, end=look_ahead, event=True, expand=True):
                comp = item.icalendar_component
                uid = str(comp.get("uid", ""))
                summary = str(comp.get("summary", ""))
                dtstart = comp.get("dtstart")
                start_dt = _to_utc(dtstart.dt) if dtstart else None
                dtend = comp.get("dtend")
                end_dt = _to_utc(dtend.dt) if dtend else None

                if not uid or start_dt is None:
                    continue

                if uid not in seen:
                    seen.add(uid)
                    events.append(EventEnvelope(
                        source=source, kind="caldav.event.upcoming", occurred_at=now,
                        attrs={
                            "uid": uid, "summary": summary,
                            "start": start_dt.isoformat(),
                            **({"end": end_dt.isoformat()} if end_dt else {}),
                            **({"calendar": cal_name} if cal_name else {}),
                        },
                    ))

                minutes_until = (start_dt - now).total_seconds() / 60
                if 0 <= minutes_until <= soon_minutes and uid not in starting_soon_seen:
                    starting_soon_seen.add(uid)
                    events.append(EventEnvelope(
                        source=source, kind="caldav.event.starting_soon", occurred_at=now,
                        attrs={
                            "uid": uid, "summary": summary,
                            "start": start_dt.isoformat(),
                            "minutes_until": round(minutes_until, 1),
                            **({"calendar": cal_name} if cal_name else {}),
                        },
                    ))
    return events


@plugin.action("caldav.add_event",
               description="Create a new calendar event via CalDAV",
               expects={"summary": "string", "start": "datetime", "end": "datetime",
                        "calendar?": "string", "all_day?": "boolean"})
def add_event(plugin_config: dict, action: ActionInvocation, _runtime) -> ActionResult:
    import caldav
    args = action.args
    url, username, password = _creds(plugin_config)
    with caldav.DAVClient(url=url, username=username, password=password) as client:
        principal = client.principal()
        cal = _get_calendar(principal, str(args.get("calendar", plugin_config.get("default_calendar", "personal"))))
        event = cal.save_event(
            dtstart=datetime.fromisoformat(str(args["start"])),
            dtend=datetime.fromisoformat(str(args["end"])),
            summary=str(args["summary"]),
        )
        uid = str(event.icalendar_component.get("uid", ""))
    return ActionResult(ok=True, code="caldav.add_event", outputs={"uid": uid})


@plugin.action("caldav.add_todo",
               description="Create a new todo/task via CalDAV",
               expects={"summary": "string", "due": "datetime", "calendar?": "string"})
def add_todo(plugin_config: dict, action: ActionInvocation, _runtime) -> ActionResult:
    import caldav
    args = action.args
    url, username, password = _creds(plugin_config)
    with caldav.DAVClient(url=url, username=username, password=password) as client:
        principal = client.principal()
        cal = _get_calendar(principal, str(args.get("calendar", plugin_config.get("default_calendar", "personal"))))
        todo = cal.save_todo(
            summary=str(args["summary"]),
            due=datetime.fromisoformat(str(args["due"])),
        )
        uid = str(todo.icalendar_component.get("uid", ""))
    return ActionResult(ok=True, code="caldav.add_todo", outputs={"uid": uid})


@plugin.action("caldav.complete_todo",
               description="Mark a CalDAV todo as completed by UID",
               expects={"uid": "string", "calendar?": "string"})
def complete_todo(plugin_config: dict, action: ActionInvocation, _runtime) -> ActionResult:
    import caldav
    args = action.args
    url, username, password = _creds(plugin_config)
    with caldav.DAVClient(url=url, username=username, password=password) as client:
        principal = client.principal()
        cal = _get_calendar(principal, str(args.get("calendar", plugin_config.get("default_calendar", "personal"))))
        uid = str(args["uid"])
        for item in cal.todos():
            if str(item.icalendar_component.get("uid", "")) == uid:
                item.complete()
                return ActionResult(ok=True, code="caldav.complete_todo", outputs={"uid": uid})
    return ActionResult(ok=False, code="caldav.complete_todo.not_found",
                        message=f"todo uid {args['uid']} not found")


def register(registry: Registry, config: dict[str, Any] | None = None) -> None:
    plugin.register_all(registry, config)


# ── helpers ──────────────────────────────────────────────────────────────────

def _creds(config: dict) -> tuple[str, str, str]:
    return str(config["url"]), str(config["username"]), str(config["password"])


def _get_calendar(principal, name: str):
    for cal in principal.calendars():
        if getattr(cal, "name", "") == name:
            return cal
    cals = principal.calendars()
    if cals:
        return cals[0]
    raise ValueError(f"no calendar found matching {name!r}")


def _to_utc(dt) -> datetime:
    if isinstance(dt, datetime):
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    # date-only → midnight UTC
    return datetime(dt.year, dt.month, dt.day, tzinfo=timezone.utc)
```

- [ ] **Step 5: Run tests**

```bash
cd /home/user/work/code/call-baxter/packages/call-baxter
uv run pytest tests/test_plugin_caldav.py -v
```

Expected: all pass.

- [ ] **Step 6: Commit**

```bash
cd /home/user/work/code/call-baxter/packages/call-baxter
git add src/call_baxter/plugins/caldav.py tests/test_plugin_caldav.py pyproject.toml uv.lock
git commit -m "feat: add caldav plugin (upcoming/starting-soon poller + add/complete actions)"
```

---

## Task 7: Full test suite green check

- [ ] **Step 1: Run the full suite**

```bash
cd /home/user/work/code/call-baxter/packages/call-baxter
uv run pytest -v
```

Expected: all existing tests still pass plus all new plugin tests.

- [ ] **Step 2: Commit if anything needed fixing**

```bash
git add -p
git commit -m "fix: ensure all tests pass after plugin additions"
```

---

## Task 8: Update docs

- [ ] **Step 1: Append to `docs/plugin-system.md`**

Add a section describing the new DSL after the existing content:

```markdown
## Decorator-based plugin DSL (PluginBuilder)

New plugins can use `PluginBuilder` from `call_baxter.dsl` to reduce boilerplate.

```python
from call_baxter.dsl import PluginBuilder
from call_baxter.registry import Registry

plugin = PluginBuilder("myplugin")

@plugin.event("myplugin.thing", description="A thing happened",
               yields={"ref": "string", "label?": "string"})
def _(): pass

@plugin.poller("myplugin.check", description="Poll for things")
def poll(config: dict) -> list:
    ...

@plugin.action("myplugin.do", description="Do something",
               expects={"target": "string"})
def do_action(plugin_config: dict, action, runtime):
    # plugin_config injected automatically when first param is named 'plugin_config'
    ...

def register(registry: Registry, config=None):
    plugin.register_all(registry, config)
```

### Field shorthand

`yields` and `expects` accept dicts of `"field_name": "type"`.
Keys ending in `?` become optional fields; all others are required.

Supported types: `string`, `integer`, `number`, `boolean`, `object`, `array`, `datetime`.

### Available plugins

| Module | Poller(s) | Action(s) | Events |
|--------|-----------|-----------|--------|
| `call_baxter.plugins.system` | `system.heartbeat` | `log.write` | `system.heartbeat` |
| `call_baxter.plugins.telegram` | `telegram.updates` | `telegram.send_message`, `telegram.answer_callback_query`, `telegram.persist_update` | `telegram.message.new`, … |
| `call_baxter.plugins.http_poll` | `http.check` | `http.request` | `http.check.ok`, `http.check.failed` |
| `call_baxter.plugins.docker_watch` | `docker.containers` | `docker.restart` | `docker.container.up`, `docker.container.down` |
| `call_baxter.plugins.mqtt` | `mqtt.subscribe` | `mqtt.publish` | `mqtt.message.received` |
| `call_baxter.plugins.caldav` | `caldav.agenda` | `caldav.add_event`, `caldav.add_todo`, `caldav.complete_todo` | `caldav.event.upcoming`, `caldav.event.starting_soon` |
| `call_baxter.plugins.zrok` | — | `zrok.run` | — |
```

- [ ] **Step 2: Commit docs**

```bash
cd /home/user/work/code/call-baxter/packages/call-baxter
git add docs/plugin-system.md
git commit -m "docs: document PluginBuilder DSL and new plugins in plugin-system.md"
```
