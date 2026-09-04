from __future__ import annotations

from datetime import datetime
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, model_validator

from .context import ContextSpec


_TEMPLATE_PATTERN = re.compile(r'\{\{\s*([^}]+?)\s*\}\}')
_VARIABLE_NAME_PATTERN = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*$')
_PATH_PATTERN = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$')
_GROUP_PATTERN = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$')


def _template_refs(value: Any) -> list[str]:
    if isinstance(value, str):
        return [match.group(1).strip() for match in _TEMPLATE_PATTERN.finditer(value)]
    if isinstance(value, list):
        refs: list[str] = []
        for item in value:
            refs.extend(_template_refs(item))
        return refs
    if isinstance(value, dict):
        refs = []
        for item in value.values():
            refs.extend(_template_refs(item))
        return refs
    return []


def _action_template_refs(action: 'ActionInvocation') -> list[str]:
    refs = _template_refs(action.args)
    for follow_up in (*action.on_success, *action.on_error):
        refs.extend(_action_template_refs(follow_up))
    return refs


class EventDefinition(BaseModel):
    kind: str
    description: str
    yields: ContextSpec


ACTION_EXECUTOR_CONTRACT_VERSION = 'action-executor-contract/1'


class ActionExecutionContract(BaseModel):
    """Versioned, fail-closed replay-safety declaration for one action executor."""

    model_config = ConfigDict(extra='forbid', frozen=True)

    version: Literal['action-executor-contract/1'] = 'action-executor-contract/1'
    replay_safety: Literal[
        'pure_read_only',
        'locally_idempotent',
        'externally_idempotent',
        'non_idempotent',
        'unknown',
    ] = 'unknown'
    side_effect_scope: Literal['none', 'local', 'external', 'unknown'] = 'unknown'
    authorization_scope: Literal[
        'selected_rule_policy',
        'runtime_local',
        'runtime_external',
        'unknown',
    ] = 'unknown'
    idempotency: Literal[
        'not_required',
        'local_durable_key',
        'external_durable_key',
        'unsupported',
        'unknown',
    ] = 'unknown'
    retry_safety: Literal['safe', 'unsafe', 'unknown'] = 'unknown'


ACTION_EXECUTOR_AUTHORIZATION_IDENTITY_VERSION = (
    'action-executor-authorization-identity/1'
)


class ActionExecutorAuthorizationIdentity(BaseModel):
    """Non-secret stable executor principal evidence derived from active credentials."""

    model_config = ConfigDict(extra='forbid', frozen=True)

    version: Literal['action-executor-authorization-identity/1'] = (
        'action-executor-authorization-identity/1'
    )
    provider: Literal['telegram_bot']
    subject: StrictStr = Field(min_length=1)


ACTION_EXECUTION_PROVENANCE_VERSION = 'action-execution-provenance/1'


class ActionAuthorizationContext(BaseModel):
    """Durable authorization evidence available at rule-selected execution time."""

    model_config = ConfigDict(extra='forbid', frozen=True)

    kind: Literal['selected_rule_policy'] = 'selected_rule_policy'
    event_ref: StrictStr
    rule_id: StrictStr
    rule_set_fingerprint: StrictStr
    policy_evaluator_version: StrictStr
    executor_authorization_scope: Literal[
        'selected_rule_policy',
        'runtime_local',
        'runtime_external',
        'unknown',
    ]
    executor_authorization_identity: ActionExecutorAuthorizationIdentity | None = None


class ActionExecutionProvenance(BaseModel):
    """Versioned execution metadata recorded only for attributed rule actions."""

    model_config = ConfigDict(extra='forbid', frozen=True)

    version: Literal['action-execution-provenance/1'] = 'action-execution-provenance/1'
    authorization: ActionAuthorizationContext
    executor_contract: ActionExecutionContract
    idempotency_identity: StrictStr | None = None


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


class RateLimitSpec(BaseModel):
    """Fixed-window rule limiter keyed by a scalar value from ``event.attrs``."""

    model_config = ConfigDict(extra='forbid')

    key_attr: StrictStr
    max_count: StrictInt = Field(gt=0)
    window_seconds: StrictInt = Field(gt=0, le=31 * 24 * 60 * 60)

    @model_validator(mode='after')
    def validate_key_attr(self) -> 'RateLimitSpec':
        if not _PATH_PATTERN.fullmatch(self.key_attr):
            raise ValueError('rate_limit.key_attr must be a dotted event attribute path')
        return self


class RuleSpec(BaseModel):
    id: str
    enabled: bool = True
    match: MatchSpec
    actions: list[ActionInvocation] = Field(default_factory=list)
    execution_mode: Literal['sequential', 'parallel'] = 'sequential'
    stop_on_error: bool = False
    priority: StrictInt = Field(default=0, ge=-1_000_000, le=1_000_000)
    conflict_group: StrictStr | None = None
    rate_limit: RateLimitSpec | None = None
    variables: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode='after')
    def validate_policy(self) -> 'RuleSpec':
        if self.conflict_group is not None and not _GROUP_PATTERN.fullmatch(self.conflict_group):
            raise ValueError(
                'conflict_group must be 1-128 letters, digits, dot, underscore, colon, or hyphen'
            )
        for name in self.variables:
            if not _VARIABLE_NAME_PATTERN.fullmatch(name):
                raise ValueError(f'invalid rule variable name: {name!r}')

        graph: dict[str, set[str]] = {name: set() for name in self.variables}
        for name, value in self.variables.items():
            for ref in _template_refs(value):
                if ref.startswith('vars.'):
                    path = ref[len('vars.'):]
                    if not _PATH_PATTERN.fullmatch(path):
                        raise ValueError(f'invalid rule variable reference: {ref!r}')
                    dependency = path.split('.', 1)[0]
                    if dependency not in self.variables:
                        raise ValueError(f'undefined rule variable: {dependency}')
                    graph[name].add(dependency)
                    continue
                if ref in {'event.kind', 'event.source', 'event.subject_ref'}:
                    continue
                if ref.startswith('event.attrs.') and _PATH_PATTERN.fullmatch(
                    ref[len('event.attrs.'):]
                ):
                    continue
                raise ValueError(f'invalid rule variable template reference: {ref!r}')

        visiting: set[str] = set()
        visited: set[str] = set()

        def visit(name: str) -> None:
            if name in visited:
                return
            if name in visiting:
                raise ValueError(f'recursive rule variable: {name}')
            visiting.add(name)
            for dependency in sorted(graph[name]):
                visit(dependency)
            visiting.remove(name)
            visited.add(name)

        for name in sorted(graph):
            visit(name)

        for action in self.actions:
            for ref in _action_template_refs(action):
                if not ref.startswith('vars.'):
                    continue
                path = ref[len('vars.'):]
                if not _PATH_PATTERN.fullmatch(path):
                    raise ValueError(f'invalid rule variable reference: {ref!r}')
                root = path.split('.', 1)[0]
                if root not in self.variables:
                    raise ValueError(f'undefined rule variable: {root}')
        return self


class RulePolicyOutcome(BaseModel):
    rule_id: str
    outcome: Literal[
        'selected',
        'conflict_skipped',
        'rate_limited',
        'rate_limit_key_missing',
        'rate_limit_key_invalid',
    ]
    details: dict[str, Any] = Field(default_factory=dict)


class PolicyRateLimitDecisionInput(BaseModel):
    """Durable pre-decision fixed-window evidence for one limiter evaluation."""

    model_config = ConfigDict(extra='forbid')

    key_attr: StrictStr
    key_value: StrictStr
    window_start: StrictStr
    count_before: StrictInt = Field(ge=0)
    limit: StrictInt = Field(gt=0)
    window_seconds: StrictInt = Field(gt=0)


class PolicyDecisionInput(BaseModel):
    """Versioned deterministic inputs required to replay one policy decision."""

    model_config = ConfigDict(extra='forbid')

    evaluator_version: StrictStr
    rate_limit: PolicyRateLimitDecisionInput | None = None


class SimulatedRuleSelection(BaseModel):
    rule_id: str
    action_kinds: list[str] = Field(default_factory=list)


class PolicySimulationResult(BaseModel):
    simulation: Literal[True] = True
    simulation_scope: Literal['current_policy'] = 'current_policy'
    historical_replay: Literal[False] = False
    event_ref: str
    recorded_rule_set_fingerprint: str | None = None
    active_rule_set_fingerprint: str
    recorded_evaluator_version: str | None = None
    provenance_status: Literal['known_same', 'known_changed', 'legacy_unknown']
    historical_replay_blocker: str
    rate_limit_state: Literal['read_only_current_snapshot'] = 'read_only_current_snapshot'
    matched_rule_ids: list[str] = Field(default_factory=list)
    policy_outcomes: list[RulePolicyOutcome] = Field(default_factory=list)
    recorded_policy_outcomes: list[RulePolicyOutcome] = Field(default_factory=list)
    recorded_outcomes_match: bool | None = None
    selected_rules: list[SimulatedRuleSelection] = Field(default_factory=list)


class PolicyReplayResult(BaseModel):
    replay_scope: Literal['recorded_policy'] = 'recorded_policy'
    historical_replay: bool = False
    replay_classification: Literal[
        'historical_replay',
        'known_changed',
        'legacy_unknown',
        'unsupported_evaluator',
        'incomplete_evidence',
    ]
    event_ref: str
    recorded_rule_set_fingerprint: str | None = None
    active_rule_set_fingerprint: str
    recorded_evaluator_version: str | None = None
    supported_evaluator_version: str
    replay_blocker: str | None = None
    recorded_policy_outcomes: list[RulePolicyOutcome] = Field(default_factory=list)
    replayed_policy_outcomes: list[RulePolicyOutcome] = Field(default_factory=list)
    outcomes_match: bool | None = None
    selected_rules: list[SimulatedRuleSelection] = Field(default_factory=list)
    action_replay: Literal[False] = False
    action_replay_blockers: list[str] = Field(default_factory=list)


ACTION_REPLAY_ELIGIBILITY_VERSION = 'action-replay-eligibility/1'


class ActionReplayEligibilityItem(BaseModel):
    ref: str
    kind: str
    action_chain_ref: str | None = None
    rule_id: str | None = None
    rule_action_index: int | None = None
    eligible: bool = False
    blockers: list[str] = Field(default_factory=list)
    provenance_version: str | None = None
    authorization: ActionAuthorizationContext | None = None
    recorded_executor_contract: ActionExecutionContract | None = None
    active_executor_contract: ActionExecutionContract | None = None
    active_executor_authorization_identity: ActionExecutorAuthorizationIdentity | None = None
    idempotency_identity: str | None = None


class ActionReplayChainEligibility(BaseModel):
    rule_id: str
    action_chain_ref: str
    rule_action_index: int | None = None
    eligible: bool = False
    blockers: list[str] = Field(default_factory=list)
    actions: list[ActionReplayEligibilityItem] = Field(default_factory=list)


class ActionReplayEligibilityResult(BaseModel):
    analysis_version: Literal['action-replay-eligibility/1'] = 'action-replay-eligibility/1'
    analysis_scope: Literal['recorded_selected_actions'] = 'recorded_selected_actions'
    action_replay: Literal[False] = False
    event_ref: str
    historical_policy_replay: bool = False
    policy_replay_classification: str
    policy_outcomes_match: bool | None = None
    selected_chain_count: int = 0
    eligible_chain_count: int = 0
    all_selected_chains_eligible: bool = False
    truncated: bool = False
    blockers: list[str] = Field(default_factory=list)
    chains: list[ActionReplayChainEligibility] = Field(default_factory=list)


class ScheduleSpec(BaseModel):
    name: str = Field(min_length=1)
    poller: str = Field(min_length=1)
    interval_seconds: int = Field(gt=0)
    enabled: bool = True
    config: dict[str, Any] = Field(default_factory=dict)


class IngressResult(BaseModel):
    ingress_name: str
    ingress_ref: str | None = None
    reingest_of: str | None = None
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
    policy_outcomes: list[RulePolicyOutcome] = Field(default_factory=list)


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
