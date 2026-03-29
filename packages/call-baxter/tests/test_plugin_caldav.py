# tests/test_plugin_caldav.py
from __future__ import annotations
import sys
from pathlib import Path

CDV_SRC = Path.home() / "work/code/cdv/src"
if CDV_SRC.exists() and str(CDV_SRC) not in sys.path:
    sys.path.insert(0, str(CDV_SRC))

from datetime import datetime, timezone, timedelta
from unittest.mock import MagicMock, patch
import pytest
from call_baxter.registry import Registry
from call_baxter.models import ActionInvocation


def _load(config=None):
    from call_baxter.plugins import caldav as caldav_plugin
    r = Registry()
    caldav_plugin.register(r, config or {})
    return r


def _make_vcal_event(uid: str, summary: str, start: datetime) -> MagicMock:
    """Fake caldav event wrapper with icalendar_component."""
    comp = MagicMock()
    comp.get.side_effect = lambda k, default=None: {
        "uid": uid,
        "summary": summary,
        "dtstart": MagicMock(dt=start),
        "dtend": MagicMock(dt=start + timedelta(hours=1)),
    }.get(k, default)
    event_wrapper = MagicMock()
    event_wrapper.icalendar_component = comp
    return event_wrapper


def _make_caldav_principal(events: list) -> MagicMock:
    calendar = MagicMock()
    calendar.name = "personal"
    calendar.search.return_value = events
    principal = MagicMock()
    principal.calendars.return_value = [calendar]
    return principal


def _patch_dav(events: list):
    """Return a context manager patch for caldav.DAVClient."""
    principal = _make_caldav_principal(events)
    mock_client = MagicMock()
    mock_client.principal.return_value = principal
    mock_dav = MagicMock()
    mock_dav.return_value.__enter__ = MagicMock(return_value=mock_client)
    mock_dav.return_value.__exit__ = MagicMock(return_value=False)
    return patch("caldav.DAVClient", mock_dav)


def test_events_registered():
    r = _load()
    assert "caldav.event.upcoming" in r.event_definitions
    assert "caldav.event.starting_soon" in r.event_definitions


def test_poller_and_actions_registered():
    r = _load()
    assert "caldav.agenda" in r.poller_definitions
    assert "caldav.add_event" in r.action_definitions
    assert "caldav.add_todo" in r.action_definitions
    assert "caldav.complete_todo" in r.action_definitions


def test_poll_emits_upcoming_for_new_event():
    r = _load({"url": "https://cal.example.com", "username": "u", "password": "p"})
    now = datetime.now(timezone.utc)
    future = now + timedelta(hours=3)
    fake_event = _make_vcal_event("uid-1", "Team Meeting", future)

    with _patch_dav([fake_event]):
        state = set()
        events = r.poller_handlers["caldav.agenda"](
            {"url": "https://cal.example.com", "username": "u", "password": "p", "_seen": state}
        )

    upcoming = [e for e in events if e.kind == "caldav.event.upcoming"]
    assert any(e.attrs.get("uid") == "uid-1" for e in upcoming)


def test_poll_no_duplicate_for_seen_event():
    r = _load()
    now = datetime.now(timezone.utc)
    future = now + timedelta(hours=3)
    fake_event = _make_vcal_event("uid-2", "Stand-up", future)

    with _patch_dav([fake_event]):
        state = {"uid-2"}  # already seen
        events = r.poller_handlers["caldav.agenda"](
            {"url": "https://cal.example.com", "username": "u", "password": "p", "_seen": state}
        )

    assert not any(
        e.attrs.get("uid") == "uid-2" and e.kind == "caldav.event.upcoming"
        for e in events
    )


def test_poll_emits_starting_soon():
    r = _load()
    now = datetime.now(timezone.utc)
    soon = now + timedelta(minutes=10)
    fake_event = _make_vcal_event("uid-3", "Quick Call", soon)

    with _patch_dav([fake_event]):
        state = {"uid-3"}  # already seen as upcoming
        events = r.poller_handlers["caldav.agenda"](
            {
                "url": "https://cal.example.com",
                "username": "u",
                "password": "p",
                "_seen": state,
                "soon_minutes": 15,
            }
        )

    assert any(
        e.kind == "caldav.event.starting_soon" and e.attrs.get("uid") == "uid-3"
        for e in events
    )
