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
    c.attrs = {"State": {"Running": running, "Status": c.status}}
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
    c_running = _make_container("myapp", True)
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

    assert any(e.kind == "docker.container.up" and e.attrs["name"] == "myapp" for e in events1)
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
        events = r.poller_handlers["docker.containers"]({"_state": {}})

    assert len(events) == 1
    assert events[0].kind == "docker.container.down"
    assert "daemon" in events[0].attrs.get("reason", "").lower()
