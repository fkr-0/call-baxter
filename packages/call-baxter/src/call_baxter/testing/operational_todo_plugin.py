from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import time
from typing import Any

from ..context import ContextFieldSpec, ContextSpec
from ..models import (
    ActionDefinition,
    ActionInvocation,
    ActionResult,
    EventDefinition,
    EventEnvelope,
    IngressDefinition,
)
from ..registry import Registry


def register(registry: Registry, _config: dict[str, Any] | None = None) -> None:
    registry.add_event_type(
        EventDefinition(
            kind="todo.acceptance.event",
            description="Operational TODO acceptance event",
            yields=ContextSpec(
                required=[
                    ContextFieldSpec(
                        name="marker_path",
                        type="string",
                        description="Marker path written by the acceptance action",
                    ),
                    ContextFieldSpec(
                        name="delay_seconds",
                        type="number",
                        description="Artificial action delay",
                    ),
                ]
            ),
        )
    )
    registry.add_action_type(
        ActionDefinition(
            kind="todo.acceptance.marker",
            description="Sleep, then write a marker file",
            expects=ContextSpec(
                required=[
                    ContextFieldSpec(
                        name="marker_path",
                        type="string",
                        description="Marker path to write",
                    ),
                    ContextFieldSpec(
                        name="delay_seconds",
                        type="number",
                        description="Artificial action delay",
                    ),
                ]
            ),
        ),
        _execute_marker,
    )
    registry.add_ingress(
        IngressDefinition(
            name="todo.acceptance",
            description="Operational TODO acceptance ingress",
        ),
        _handle_ingress,
    )


def _handle_ingress(payload: dict[str, Any]) -> list[EventEnvelope]:
    if payload.get("fail_ingress"):
        raise RuntimeError("intentional ingress failure")
    return [
        EventEnvelope(
            source="todo-acceptance",
            kind="todo.acceptance.event",
            occurred_at=datetime.now(timezone.utc),
            attrs={
                "marker_path": str(payload["marker_path"]),
                "delay_seconds": float(payload["delay_seconds"]),
            },
        )
    ]


def _execute_marker(action: ActionInvocation, _runtime: object) -> ActionResult:
    delay_seconds = float(action.args["delay_seconds"])
    marker_path = Path(str(action.args["marker_path"]))
    time.sleep(delay_seconds)
    marker_path.write_text("completed\n", encoding="utf-8")
    return ActionResult(
        ok=True,
        code="todo.acceptance.marker",
        outputs={"marker_path": str(marker_path)},
    )
