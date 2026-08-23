from __future__ import annotations

from collections.abc import Callable
from typing import Any, Protocol

from .models import (
    ActionDefinition,
    ActionExecutionContract,
    ActionExecutorAuthorizationIdentity,
    ActionInvocation,
    ActionResult,
    EventDefinition,
    EventEnvelope,
    IngressDefinition,
    PollerDefinition,
)


class RuntimeContext(Protocol):
    def publish_event(self, event: EventEnvelope) -> Any: ...


ActionExecutor = Callable[[ActionInvocation, RuntimeContext], ActionResult]
IngressHandler = Callable[[dict[str, Any]], list[EventEnvelope]]
PollerHandler = Callable[[dict[str, Any]], list[EventEnvelope]]


class Registry:
    def __init__(self) -> None:
        self.event_definitions: dict[str, EventDefinition] = {}
        self.action_definitions: dict[str, ActionDefinition] = {}
        self.action_executors: dict[str, ActionExecutor] = {}
        self.action_execution_contracts: dict[str, ActionExecutionContract] = {}
        self.action_executor_authorization_identities: dict[
            str, ActionExecutorAuthorizationIdentity
        ] = {}
        self.ingress_definitions: dict[str, IngressDefinition] = {}
        self.ingress_handlers: dict[str, IngressHandler] = {}
        self.poller_definitions: dict[str, PollerDefinition] = {}
        self.poller_handlers: dict[str, PollerHandler] = {}
        self.loaded_plugins: list[str] = []

    def add_event_type(self, definition: EventDefinition) -> None:
        self._require_unique(self.event_definitions, definition.kind, 'event kind')
        self.event_definitions[definition.kind] = definition

    def add_action_type(
        self,
        definition: ActionDefinition,
        executor: ActionExecutor | None = None,
        *,
        execution_contract: ActionExecutionContract | None = None,
        executor_authorization_identity: ActionExecutorAuthorizationIdentity | None = None,
    ) -> None:
        self._require_unique(self.action_definitions, definition.kind, 'action kind')
        self.action_definitions[definition.kind] = definition
        contract = execution_contract or ActionExecutionContract()
        self.action_execution_contracts[definition.kind] = contract
        if executor_authorization_identity is not None:
            if contract.authorization_scope not in {'runtime_local', 'runtime_external'}:
                raise ValueError(
                    'executor authorization identity requires runtime-local or '
                    f'runtime-external authorization: {definition.kind}'
                )
            self.action_executor_authorization_identities[definition.kind] = (
                executor_authorization_identity
            )
        if executor is not None:
            self.action_executors[definition.kind] = executor

    def add_ingress(self, definition: IngressDefinition, handler: IngressHandler) -> None:
        self._require_unique(self.ingress_definitions, definition.name, 'ingress name')
        self.ingress_definitions[definition.name] = definition
        self.ingress_handlers[definition.name] = handler

    def add_poller(self, definition: PollerDefinition, handler: PollerHandler) -> None:
        self._require_unique(self.poller_definitions, definition.name, 'poller name')
        self.poller_definitions[definition.name] = definition
        self.poller_handlers[definition.name] = handler

    @staticmethod
    def _require_unique(mapping: dict[str, Any], key: str, label: str) -> None:
        if key in mapping:
            raise ValueError(f'duplicate {label} registered: {key}')
