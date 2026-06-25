from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .models import EventEnvelope, IngressResult, PollerRunResult, PublishResult
from .runtime_rules import RuleEngine
from .runtime_state import RuntimeState


@dataclass
class EventBus:
    state: RuntimeState
    rules: RuleEngine

    def publish_event(self, event: EventEnvelope) -> PublishResult:
        registry, rule_specs = self.state.snapshot()
        return self.rules.publish_event(event, registry, rule_specs)

    def run_ingress(self, name: str, payload: dict[str, Any]) -> IngressResult:
        registry, _ = self.state.snapshot()
        handler = registry.ingress_handlers.get(name)
        if handler is None:
            raise KeyError(f'unknown ingress: {name}')
        refs: list[str] = []
        for event in handler(payload):
            try:
                refs.append(self.publish_event(event).event_ref)
            except Exception as exc:
                refs.append(f'error:{exc}')
        return IngressResult(ingress_name=name, emitted_refs=refs)

    def run_poller(self, name: str, config: dict[str, Any] | None = None) -> PollerRunResult:
        registry, _ = self.state.snapshot()
        handler = registry.poller_handlers.get(name)
        if handler is None:
            raise KeyError(f'unknown poller: {name}')
        refs: list[str] = []
        for event in handler(config or {}):
            try:
                refs.append(self.publish_event(event).event_ref)
            except Exception as exc:
                refs.append(f'error:{exc}')
        return PollerRunResult(poller_name=name, emitted_refs=refs)
