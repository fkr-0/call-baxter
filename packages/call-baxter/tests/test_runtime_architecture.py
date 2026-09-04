from __future__ import annotations

import inspect
from typing import get_type_hints

from call_baxter.runtime import RuntimeApp
from call_baxter.runtime_actions import ActionRunner
from call_baxter.runtime_events import EventBus
from call_baxter.runtime_rules import RuleEngine
from call_baxter.runtime_schedules import ScheduleManager
from call_baxter.runtime_state import RuntimeState


def test_runtime_app_is_composed_from_focused_runtime_collaborators() -> None:
    hints = get_type_hints(RuntimeApp)

    assert hints['state'] is RuntimeState
    assert hints['actions'] is ActionRunner
    assert hints['rules'] is RuleEngine
    assert hints['events'] is EventBus
    assert hints['schedules'] is ScheduleManager


def test_runtime_app_public_surface_stays_a_thin_facade() -> None:
    public_methods = [
        name
        for name, member in inspect.getmembers(RuntimeApp, inspect.isfunction)
        if not name.startswith('_')
    ]

    assert public_methods == [
        'action_context',
        'event_context',
        'execute_action',
        'health',
        'list_actions',
        'list_events',
        'list_ingress',
        'list_ingress_runs',
        'list_plugins',
        'list_pollers',
        'list_rules',
        'publish_event',
        'reingest_ingress',
        'reload',
        'run_due_schedules',
        'run_ingress',
        'run_poller',
        'sync_schedules',
    ]
