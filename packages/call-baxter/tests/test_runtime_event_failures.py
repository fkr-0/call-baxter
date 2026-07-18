from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from call_baxter.config import RuntimeFileConfig
from call_baxter.models import EventEnvelope, IngressDefinition, PollerDefinition
from call_baxter.registry import Registry
from call_baxter.runtime import RuntimeApp
from call_baxter.store.db import Database


def _unknown_event() -> EventEnvelope:
    return EventEnvelope(
        source='broken',
        kind='unknown.event',
        occurred_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )


def _runtime(tmp_path: Path) -> RuntimeApp:
    db = Database(tmp_path / 'state.db')
    db.init_schema()
    registry = Registry()
    registry.add_ingress(
        IngressDefinition(name='broken.ingress', description='Broken ingress'),
        lambda payload: [_unknown_event()],
    )
    registry.add_poller(
        PollerDefinition(name='broken.poller', description='Broken poller'),
        lambda config: [_unknown_event()],
    )
    return RuntimeApp(
        config=RuntimeFileConfig(rules_dir=str(tmp_path), schedules=[]),
        db=db,
        registry=registry,
        rules=[],
    )


def test_ingress_propagates_event_publication_failure(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)

    with pytest.raises(KeyError, match='unknown event kind'):
        runtime.run_ingress('broken.ingress', {})


def test_poller_propagates_event_publication_failure(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)

    with pytest.raises(KeyError, match='unknown event kind'):
        runtime.run_poller('broken.poller', {})
