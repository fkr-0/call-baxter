from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from .context import ContextSpec


class EventDefinition(BaseModel):
    kind: str
    description: str
    yields: ContextSpec


class ActionDefinition(BaseModel):
    kind: str
    description: str
    expects: ContextSpec


class IngressDefinition(BaseModel):
    name: str
    description: str


class PollerDefinition(BaseModel):
    name: str
    description: str


class EventEnvelope(BaseModel):
    source: str
    kind: str
    subject_ref: str | None = None
    occurred_at: datetime
    attrs: dict[str, Any] = Field(default_factory=dict)
    raw_ref: str | None = None
    trace_id: str | None = None
    cancel_propagation: bool = False


class ActionInvocation(BaseModel):
    kind: str
    subject_ref: str | None = None
    args: dict[str, Any] = Field(default_factory=dict)
    on_success: list['ActionInvocation'] = Field(default_factory=list)
    on_error: list['ActionInvocation'] = Field(default_factory=list)


class ActionResult(BaseModel):
    ok: bool
    code: str = 'ok'
    message: str | None = None
    outputs: dict[str, Any] = Field(default_factory=dict)


class MatchSpec(BaseModel):
    source: str | None = None
    kind: str
    attrs: dict[str, Any] = Field(default_factory=dict)


class RuleSpec(BaseModel):
    id: str
    enabled: bool = True
    match: MatchSpec
    actions: list[ActionInvocation] = Field(default_factory=list)
    execution_mode: Literal['sequential', 'parallel'] = 'sequential'
    stop_on_error: bool = False


class ScheduleSpec(BaseModel):
    name: str = Field(min_length=1)
    poller: str = Field(min_length=1)
    interval_seconds: int = Field(gt=0)
    enabled: bool = True
    config: dict[str, Any] = Field(default_factory=dict)


class IngressResult(BaseModel):
    ingress_name: str
    emitted_refs: list[str] = Field(default_factory=list)
    matched_rule_ids: list[str] = Field(default_factory=list)
    action_refs: list[str] = Field(default_factory=list)


class PollerRunResult(BaseModel):
    poller_name: str
    emitted_refs: list[str] = Field(default_factory=list)


class PublishResult(BaseModel):
    event_ref: str
    matched_rule_ids: list[str] = Field(default_factory=list)
    action_refs: list[str] = Field(default_factory=list)


class RuleLoadResult(BaseModel):
    count: int
    ids: list[str] = Field(default_factory=list)


class HealthStatus(BaseModel):
    ok: bool = True
    plugin_count: int
    rule_count: int
    event_count: int
    action_count: int
    schedule_count: int
    mode: Literal['local', 'daemon']
