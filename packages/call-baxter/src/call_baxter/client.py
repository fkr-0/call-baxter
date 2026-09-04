from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Protocol

import httpx

from .config import RuntimeFileConfig, operator_config_view
from .models import ActionInvocation, EventEnvelope
from .runtime import RuntimeApp, build_runtime
from .runtime_policy import PolicyReadService


class RuntimeClient(Protocol):
    def health(self) -> dict[str, Any]: ...
    def config(self) -> dict[str, Any]: ...
    def reload(self) -> dict[str, Any]: ...
    def list_plugins(self) -> list[str]: ...
    def list_rules(self) -> list[dict[str, Any]]: ...
    def event_context(self, kind: str | None = None) -> Any: ...
    def action_context(self, kind: str | None = None) -> Any: ...
    def list_events(self, kind: str | None = None) -> list[dict[str, Any]]: ...
    def list_actions(self, kind: str | None = None) -> list[dict[str, Any]]: ...
    def list_policy_outcomes(
        self,
        *,
        event_ref: str | None = None,
        rule_id: str | None = None,
        outcome: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]: ...
    def simulate_policy(self, event_ref: str) -> dict[str, Any]: ...
    def replay_policy(self, event_ref: str) -> dict[str, Any]: ...
    def action_replay_eligibility(self, event_ref: str, *, limit: int = 100) -> dict[str, Any]: ...
    def publish_event(self, event: EventEnvelope) -> dict[str, Any]: ...
    def execute_action(self, action: ActionInvocation) -> dict[str, Any]: ...
    def list_ingress(self) -> list[dict[str, Any]]: ...
    def list_ingress_runs(
        self,
        *,
        ingress_name: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]: ...
    def run_ingress(self, name: str, payload: dict[str, Any]) -> dict[str, Any]: ...
    def reingest_ingress(self, ingress_ref: str) -> dict[str, Any]: ...
    def list_pollers(self) -> list[dict[str, Any]]: ...
    def run_poller(self, name: str, config: dict[str, Any] | None = None) -> dict[str, Any]: ...
    def list_schedules(self) -> list[dict[str, Any]]: ...
    def sync_schedules(self) -> list[dict[str, Any]]: ...
    def run_due_schedules(self) -> list[dict[str, Any]]: ...


class LocalRuntimeClient:
    """In-process client wrapper around a ``RuntimeApp`` instance."""

    def __init__(self, runtime: RuntimeApp):
        self.runtime = runtime

    def health(self) -> dict[str, Any]:
        return self.runtime.health().model_dump()

    def config(self) -> dict[str, Any]:
        return operator_config_view(self.runtime.state.config)

    def reload(self) -> dict[str, Any]:
        return self.runtime.reload()

    def list_plugins(self) -> list[str]:
        return self.runtime.list_plugins()

    def list_rules(self) -> list[dict[str, Any]]:
        return self.runtime.list_rules()

    def event_context(self, kind: str | None = None) -> Any:
        return self.runtime.event_context(kind)

    def action_context(self, kind: str | None = None) -> Any:
        return self.runtime.action_context(kind)

    def list_events(self, kind: str | None = None) -> list[dict[str, Any]]:
        return self.runtime.list_events(kind)

    def list_actions(self, kind: str | None = None) -> list[dict[str, Any]]:
        return self.runtime.list_actions(kind)

    def list_policy_outcomes(
        self,
        *,
        event_ref: str | None = None,
        rule_id: str | None = None,
        outcome: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        return PolicyReadService(
            self.runtime.db,
            self.runtime.state,
            self.runtime.rules,
        ).list_outcomes(
            event_ref=event_ref,
            rule_id=rule_id,
            outcome=outcome,
            limit=limit,
        )

    def simulate_policy(self, event_ref: str) -> dict[str, Any]:
        return PolicyReadService(
            self.runtime.db,
            self.runtime.state,
            self.runtime.rules,
        ).simulate_event(event_ref).model_dump()

    def replay_policy(self, event_ref: str) -> dict[str, Any]:
        return PolicyReadService(
            self.runtime.db,
            self.runtime.state,
            self.runtime.rules,
        ).replay_event(event_ref).model_dump()

    def action_replay_eligibility(
        self,
        event_ref: str,
        *,
        limit: int = 100,
    ) -> dict[str, Any]:
        return PolicyReadService(
            self.runtime.db,
            self.runtime.state,
            self.runtime.rules,
        ).action_replay_eligibility(event_ref, limit=limit).model_dump()

    def publish_event(self, event: EventEnvelope) -> dict[str, Any]:
        return self.runtime.publish_event(event).model_dump()

    def execute_action(self, action: ActionInvocation) -> dict[str, Any]:
        action_ref, result = self.runtime.execute_action(action)
        return {'action_ref': action_ref, 'result': result.model_dump()}

    def list_ingress(self) -> list[dict[str, Any]]:
        return self.runtime.list_ingress()

    def list_ingress_runs(
        self,
        *,
        ingress_name: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        return self.runtime.list_ingress_runs(ingress_name=ingress_name, limit=limit)

    def run_ingress(self, name: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self.runtime.run_ingress(name, payload).model_dump()

    def reingest_ingress(self, ingress_ref: str) -> dict[str, Any]:
        return self.runtime.reingest_ingress(ingress_ref).model_dump()

    def list_pollers(self) -> list[dict[str, Any]]:
        return self.runtime.list_pollers()

    def run_poller(self, name: str, config: dict[str, Any] | None = None) -> dict[str, Any]:
        return self.runtime.run_poller(name, config).model_dump()

    def list_schedules(self) -> list[dict[str, Any]]:
        return self.runtime.db.list_schedules()

    def sync_schedules(self) -> list[dict[str, Any]]:
        return self.runtime.sync_schedules()

    def run_due_schedules(self) -> list[dict[str, Any]]:
        return self.runtime.run_due_schedules()


class HttpRuntimeClient:
    """HTTP client for the daemon API over TCP or a Unix domain socket."""

    def __init__(self, base_url: str, api_key: str | None = None):
        self.transport_socket_path: str | None = None
        if base_url.startswith('http+unix://'):
            self.transport_socket_path = base_url.removeprefix('http+unix://')
            self.base_url = 'http://call-baxter'
        else:
            self.base_url = base_url.rstrip('/')
        self.api_key = api_key
        self._http_client: httpx.Client | None = None

    def _client(self) -> httpx.Client:
        if self._http_client is None:
            headers = (
                {'Authorization': f'Bearer {self.api_key}'}
                if self.api_key
                else None
            )
            if self.transport_socket_path is not None:
                transport = httpx.HTTPTransport(uds=self.transport_socket_path)
                self._http_client = httpx.Client(
                    base_url=self.base_url,
                    transport=transport,
                    headers=headers,
                )
            else:
                self._http_client = httpx.Client(base_url=self.base_url, headers=headers)
        return self._http_client

    def close(self) -> None:
        if self._http_client is not None:
            self._http_client.close()
            self._http_client = None

    def __enter__(self) -> HttpRuntimeClient:
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        response = self._client().get(path, params=params)
        response.raise_for_status()
        return response.json()

    def _post(self, path: str, payload: dict[str, Any] | None = None) -> Any:
        response = self._client().post(path, json=payload or {})
        response.raise_for_status()
        return response.json()

    def health(self) -> dict[str, Any]:
        return self._get('/v1/health')

    def config(self) -> dict[str, Any]:
        return self._get('/v1/config')

    def reload(self) -> dict[str, Any]:
        return self._post('/v1/reload')

    def list_plugins(self) -> list[str]:
        return self._get('/v1/plugins')['items']

    def list_rules(self) -> list[dict[str, Any]]:
        return self._get('/v1/rules')['items']

    def event_context(self, kind: str | None = None) -> Any:
        return self._get('/v1/context/events', params={'kind': kind} if kind else None)

    def action_context(self, kind: str | None = None) -> Any:
        return self._get('/v1/context/actions', params={'kind': kind} if kind else None)

    def list_events(self, kind: str | None = None) -> list[dict[str, Any]]:
        return self._get('/v1/events', params={'kind': kind} if kind else None)['items']

    def list_actions(self, kind: str | None = None) -> list[dict[str, Any]]:
        return self._get('/v1/actions', params={'kind': kind} if kind else None)['items']

    def list_policy_outcomes(
        self,
        *,
        event_ref: str | None = None,
        rule_id: str | None = None,
        outcome: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {'limit': limit}
        if event_ref is not None:
            params['event_ref'] = event_ref
        if rule_id is not None:
            params['rule_id'] = rule_id
        if outcome is not None:
            params['outcome'] = outcome
        return self._get('/v1/policy/outcomes', params=params)

    def simulate_policy(self, event_ref: str) -> dict[str, Any]:
        return self._post(f'/v1/policy/events/{event_ref}/simulate')

    def replay_policy(self, event_ref: str) -> dict[str, Any]:
        return self._post(f'/v1/policy/events/{event_ref}/replay')

    def action_replay_eligibility(
        self,
        event_ref: str,
        *,
        limit: int = 100,
    ) -> dict[str, Any]:
        return self._get(
            f'/v1/policy/events/{event_ref}/action-replay-eligibility',
            params={'limit': limit},
        )

    def publish_event(self, event: EventEnvelope) -> dict[str, Any]:
        return self._post('/v1/events/publish', event.model_dump(mode='json'))

    def execute_action(self, action: ActionInvocation) -> dict[str, Any]:
        return self._post('/v1/actions/execute', action.model_dump(mode='json'))

    def list_ingress(self) -> list[dict[str, Any]]:
        return self._get('/v1/ingress')['items']

    def list_ingress_runs(
        self,
        *,
        ingress_name: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {'limit': limit}
        if ingress_name is not None:
            params['ingress_name'] = ingress_name
        return self._get('/v1/ingress/runs', params=params)['items']

    def run_ingress(self, name: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self._post(f'/v1/ingress/{name}', payload)

    def reingest_ingress(self, ingress_ref: str) -> dict[str, Any]:
        return self._post(f'/v1/ingress/runs/{ingress_ref}/reingest')

    def list_pollers(self) -> list[dict[str, Any]]:
        return self._get('/v1/pollers')['items']

    def run_poller(self, name: str, config: dict[str, Any] | None = None) -> dict[str, Any]:
        return self._post(f'/v1/pollers/{name}/run', config or {})

    def list_schedules(self) -> list[dict[str, Any]]:
        return self._get('/v1/schedules')['items']

    def sync_schedules(self) -> list[dict[str, Any]]:
        return self._post('/v1/schedules/sync')['items']

    def run_due_schedules(self) -> list[dict[str, Any]]:
        return self._post('/v1/schedules/run-due')['items']


def build_client(
    config_file: str | Path | None,
    database_url: str | Path | None = None,
    daemon_url: str | None = None,
    daemon_api_key: str | None = None,
) -> RuntimeClient:
    """Build a local or HTTP-backed runtime client.

    Remote daemon mode does not need a local configuration file. Local mode
    does, and reports that requirement as a normal CLI-facing ``ValueError``
    rather than relying on parser/model validation side effects.
    """
    if daemon_url:
        return HttpRuntimeClient(
            daemon_url,
            api_key=daemon_api_key or os.getenv('CALL_BAXTER_API_KEY'),
        )
    if config_file is None:
        raise ValueError('local mode requires --config-file or CB_CONFIG_FILE')
    config = RuntimeFileConfig.load(config_file)
    db_path = database_url or Path(config_file).parent / 'call-baxter.db'
    return LocalRuntimeClient(build_runtime(config, db_path))


def load_payload_file(path: str | Path) -> dict[str, Any]:
    """Load a JSON payload file used by CLI ingress and event commands."""
    raw = Path(path).read_text(encoding='utf-8')
    return json.loads(raw)
