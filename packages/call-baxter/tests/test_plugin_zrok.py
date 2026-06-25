# tests/test_plugin_zrok.py
from __future__ import annotations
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


def test_rejects_disallowed_subcommand_before_subprocess():
    r = _load({"allowed_subcommands": ["share", "status", "version"]})

    with patch("subprocess.run") as mock_sub:
        inv = ActionInvocation(kind="zrok.run", args={"args": ["admin", "delete", "all"]})
        result = r.action_executors["zrok.run"](inv, None)

    assert not result.ok
    assert result.code == "zrok.run.disallowed"
    assert "admin" in result.message
    mock_sub.assert_not_called()
