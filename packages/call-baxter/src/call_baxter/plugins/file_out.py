from __future__ import annotations

from pathlib import Path
from typing import Any

from ..context import ContextFieldSpec, ContextSpec
from ..models import ActionDefinition, ActionExecutionContract, ActionInvocation, ActionResult
from ..registry import Registry


_FILE_OUT_CONTRACT = ActionExecutionContract(
    replay_safety="non_idempotent",
    side_effect_scope="local",
    authorization_scope="runtime_local",
    idempotency="unsupported",
    retry_safety="unsafe",
)
_DEFAULT_MAX_BYTES = 1024 * 1024


def register(registry: Registry, config: dict[str, Any] | None = None) -> None:
    cfg = config or {}
    base_dir_value = cfg.get("base_dir")
    if not isinstance(base_dir_value, str) or not base_dir_value.strip():
        raise ValueError("file-out plugin requires a non-empty base_dir")

    base_dir = Path(base_dir_value).expanduser().resolve()
    max_bytes = _positive_int(cfg.get("max_bytes", _DEFAULT_MAX_BYTES), name="max_bytes")
    create_parents = cfg.get("create_parents", True)
    if not isinstance(create_parents, bool):
        raise ValueError("file-out plugin create_parents must be a boolean")

    registry.add_action_type(
        ActionDefinition(
            kind="file.out",
            description="Write UTF-8 text beneath the configured file-out base directory",
            expects=ContextSpec(
                required=[
                    ContextFieldSpec(
                        name="path",
                        type="string",
                        description="Relative output path beneath the configured base directory",
                    ),
                    ContextFieldSpec(
                        name="content",
                        type="string",
                        description="UTF-8 text to write",
                    ),
                ],
                optional=[
                    ContextFieldSpec(
                        name="mode",
                        type="string",
                        description="write (default) or append",
                    )
                ],
            ),
        ),
        executor=_make_executor(
            base_dir=base_dir,
            max_bytes=max_bytes,
            create_parents=create_parents,
        ),
        execution_contract=_FILE_OUT_CONTRACT,
    )


def _make_executor(*, base_dir: Path, max_bytes: int, create_parents: bool):
    def executor(action: ActionInvocation, _runtime: object) -> ActionResult:
        relative_path = str(action.args["path"])
        target = _resolve_target(base_dir, relative_path)
        mode = str(action.args.get("mode", "write"))
        if mode not in {"write", "append"}:
            raise ValueError("file.out mode must be 'write' or 'append'")

        payload = str(action.args["content"]).encode("utf-8")
        if len(payload) > max_bytes:
            raise ValueError(
                f"file.out payload exceeds configured max_bytes ({len(payload)} > {max_bytes})"
            )

        if create_parents:
            target.parent.mkdir(parents=True, exist_ok=True)
        elif not target.parent.is_dir():
            raise ValueError(f"file.out parent directory does not exist: {target.parent}")

        with target.open("ab" if mode == "append" else "wb") as handle:
            handle.write(payload)

        return ActionResult(
            ok=True,
            code="file.out",
            outputs={
                "path": str(target),
                "mode": mode,
                "bytes_written": len(payload),
            },
        )

    return executor


def _resolve_target(base_dir: Path, relative_path: str) -> Path:
    if not relative_path.strip():
        raise ValueError("file.out path must not be empty")
    candidate = Path(relative_path)
    if candidate.is_absolute():
        raise ValueError("file.out path must be relative to the configured base_dir")

    target = (base_dir / candidate).resolve(strict=False)
    try:
        target.relative_to(base_dir)
    except ValueError as exc:
        raise ValueError("file.out path escapes the configured base_dir") from exc
    if target == base_dir:
        raise ValueError("file.out path must name a file beneath the configured base_dir")
    return target


def _positive_int(value: object, *, name: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"file-out plugin {name} must be a positive integer")
    if isinstance(value, int):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = int(value)
        except ValueError as exc:
            raise ValueError(f"file-out plugin {name} must be a positive integer") from exc
    else:
        raise ValueError(f"file-out plugin {name} must be a positive integer")
    if parsed <= 0:
        raise ValueError(f"file-out plugin {name} must be a positive integer")
    return parsed
