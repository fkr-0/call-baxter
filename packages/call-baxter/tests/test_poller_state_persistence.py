from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

from call_baxter.config import RuntimeFileConfig
from call_baxter.runtime import build_runtime


def _make_container(name: str, running: bool) -> MagicMock:
    container = MagicMock()
    container.name = name
    container.id = f'id-{name}'
    container.attrs = {'State': {'Running': running}}
    return container


def test_docker_poller_state_survives_runtime_reload(tmp_path: Path) -> None:
    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir()
    runtime = build_runtime(
        RuntimeFileConfig(plugins=['call_baxter.plugins.docker_watch'], rules_dir=str(rules_dir)),
        tmp_path / 'state.db',
    )
    mock_client = MagicMock()
    mock_client.containers.list.return_value = [_make_container('stable', True)]

    with patch('docker.from_env', return_value=mock_client):
        first = runtime.run_poller('docker.containers', {})
        runtime.reload()
        second = runtime.run_poller('docker.containers', {})

    assert len(first.emitted_refs) == 1
    assert second.emitted_refs == []


def _make_vcal_event(uid: str, summary: str, start: datetime) -> MagicMock:
    comp = MagicMock()
    comp.get.side_effect = lambda key, default=None: {
        'uid': uid,
        'summary': summary,
        'dtstart': MagicMock(dt=start),
        'dtend': MagicMock(dt=start + timedelta(hours=1)),
    }.get(key, default)
    event_wrapper = MagicMock()
    event_wrapper.icalendar_component = comp
    return event_wrapper


def _patch_dav(events: list[MagicMock]):
    calendar = MagicMock()
    calendar.name = 'personal'
    calendar.search.return_value = events
    principal = MagicMock()
    principal.calendars.return_value = [calendar]
    mock_client = MagicMock()
    mock_client.principal.return_value = principal
    mock_dav = MagicMock()
    mock_dav.return_value.__enter__ = MagicMock(return_value=mock_client)
    mock_dav.return_value.__exit__ = MagicMock(return_value=False)
    return patch('caldav.DAVClient', mock_dav)


def test_caldav_poller_seen_sets_survive_runtime_reload(tmp_path: Path) -> None:
    rules_dir = tmp_path / 'rules.d'
    rules_dir.mkdir()
    runtime = build_runtime(
        RuntimeFileConfig(plugins=['call_baxter.plugins.caldav'], rules_dir=str(rules_dir)),
        tmp_path / 'state.db',
    )
    future = datetime.now(timezone.utc) + timedelta(hours=3)
    fake_event = _make_vcal_event('uid-persisted', 'Planning', future)
    poller_config = {'url': 'https://cal.example.com', 'username': 'u', 'password': 'p'}

    with _patch_dav([fake_event]):
        first = runtime.run_poller('caldav.agenda', poller_config)
        runtime.reload()
        second = runtime.run_poller('caldav.agenda', poller_config)

    assert len(first.emitted_refs) == 1
    assert second.emitted_refs == []
