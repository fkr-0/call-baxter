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
