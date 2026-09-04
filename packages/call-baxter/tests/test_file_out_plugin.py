from __future__ import annotations

from pathlib import Path

import pytest

from call_baxter.models import ActionInvocation
from call_baxter.plugins import file_out
from call_baxter.registry import Registry


def _executor(tmp_path: Path, **config: object):
    registry = Registry()
    file_out.register(
        registry,
        {
            "base_dir": str(tmp_path / "out"),
            **config,
        },
    )
    return registry.action_executors["file.out"], registry


def test_file_out_writes_and_appends_beneath_configured_base_dir(tmp_path: Path) -> None:
    executor, registry = _executor(tmp_path)

    first = executor(
        ActionInvocation(kind="file.out", args={"path": "reports/run.txt", "content": "one\n"}),
        object(),
    )
    second = executor(
        ActionInvocation(
            kind="file.out",
            args={"path": "reports/run.txt", "content": "two\n", "mode": "append"},
        ),
        object(),
    )

    target = tmp_path / "out" / "reports" / "run.txt"
    assert target.read_text(encoding="utf-8") == "one\ntwo\n"
    assert first.ok is True
    assert first.outputs == {
        "path": str(target.resolve()),
        "mode": "write",
        "bytes_written": 4,
    }
    assert second.outputs["mode"] == "append"
    assert registry.action_execution_contracts["file.out"].side_effect_scope == "local"
    assert registry.action_execution_contracts["file.out"].replay_safety == "non_idempotent"


@pytest.mark.parametrize("path", ["../escape.txt", "/tmp/escape.txt", "", "."])
def test_file_out_rejects_paths_outside_base_dir(tmp_path: Path, path: str) -> None:
    executor, _ = _executor(tmp_path)

    with pytest.raises(ValueError, match="file.out path"):
        executor(
            ActionInvocation(kind="file.out", args={"path": path, "content": "blocked"}),
            object(),
        )


def test_file_out_rejects_oversized_payload_and_unknown_mode(tmp_path: Path) -> None:
    executor, _ = _executor(tmp_path, max_bytes=3)

    with pytest.raises(ValueError, match="max_bytes"):
        executor(
            ActionInvocation(kind="file.out", args={"path": "too-big.txt", "content": "four"}),
            object(),
        )

    with pytest.raises(ValueError, match="mode"):
        executor(
            ActionInvocation(
                kind="file.out",
                args={"path": "bad-mode.txt", "content": "ok", "mode": "truncate"},
            ),
            object(),
        )


def test_file_out_requires_explicit_base_dir_and_can_require_existing_parents(
    tmp_path: Path,
) -> None:
    with pytest.raises(ValueError, match="base_dir"):
        file_out.register(Registry(), {})

    executor, _ = _executor(tmp_path, create_parents=False)
    with pytest.raises(ValueError, match="parent directory does not exist"):
        executor(
            ActionInvocation(kind="file.out", args={"path": "missing/out.txt", "content": "x"}),
            object(),
        )
