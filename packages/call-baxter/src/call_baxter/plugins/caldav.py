# src/call_baxter/plugins/caldav.py
from __future__ import annotations

import importlib
from datetime import datetime, timedelta, timezone
from typing import Any

from ..dsl import PluginBuilder
from ..models import ActionExecutionContract, ActionInvocation, ActionResult, EventEnvelope
from ..registry import Registry

plugin = PluginBuilder("caldav")

_EXTERNAL_MUTATION = ActionExecutionContract(
    replay_safety="non_idempotent",
    side_effect_scope="external",
    authorization_scope="runtime_external",
    idempotency="unsupported",
    retry_safety="unsafe",
)


@plugin.event("caldav.event.upcoming",
              description="A new upcoming calendar event was discovered in the agenda window",
              yields={"uid": "string", "summary": "string", "start": "datetime",
                      "calendar?": "string", "end?": "datetime"})
def _(): pass


@plugin.event("caldav.event.starting_soon",
              description="A calendar event starts within the configured soon_minutes window",
              yields={"uid": "string", "summary": "string", "start": "datetime",
                      "minutes_until": "number", "calendar?": "string"})
def _(): pass  # noqa: F811


@plugin.poller("caldav.agenda",
               description="Poll CalDAV for upcoming and soon-starting events")
def poll_agenda(config: dict[str, Any], runtime: Any | None = None) -> list[EventEnvelope]:
    caldav = importlib.import_module("caldav")
    url = str(config["url"])
    username = str(config["username"])
    password = str(config["password"])
    days_ahead = int(config.get("days_ahead", 14))
    soon_minutes = float(config.get("soon_minutes", 15.0))
    source = str(config.get("source", "caldav"))
    state_key = str(config.get("state_key", source))
    seen = _load_seen(config, runtime, state_key, "seen", "_seen")
    starting_soon_seen = _load_seen(config, runtime, state_key, "soon_seen", "_soon_seen")
    now = datetime.now(timezone.utc)
    look_ahead = now + timedelta(days=days_ahead)
    events: list[EventEnvelope] = []

    with caldav.DAVClient(url=url, username=username, password=password) as client:
        principal = client.principal()
        for calendar in principal.calendars():
            cal_name = getattr(calendar, "name", "")
            for item in calendar.search(start=now, end=look_ahead, event=True, expand=True):
                comp = item.icalendar_component
                uid = str(comp.get("uid", ""))
                summary = str(comp.get("summary", ""))
                dtstart = comp.get("dtstart")
                start_dt = _to_utc(dtstart.dt) if dtstart else None
                dtend = comp.get("dtend")
                end_dt = _to_utc(dtend.dt) if dtend else None

                if not uid or start_dt is None:
                    continue

                if uid not in seen:
                    seen.add(uid)
                    events.append(EventEnvelope(
                        source=source, kind="caldav.event.upcoming", occurred_at=now,
                        attrs={
                            "uid": uid,
                            "summary": summary,
                            "start": start_dt.isoformat(),
                            **({"end": end_dt.isoformat()} if end_dt else {}),
                            **({"calendar": cal_name} if cal_name else {}),
                        },
                    ))

                minutes_until = (start_dt - now).total_seconds() / 60
                if 0 <= minutes_until <= soon_minutes and uid not in starting_soon_seen:
                    starting_soon_seen.add(uid)
                    events.append(EventEnvelope(
                        source=source, kind="caldav.event.starting_soon", occurred_at=now,
                        attrs={
                            "uid": uid,
                            "summary": summary,
                            "start": start_dt.isoformat(),
                            "minutes_until": round(minutes_until, 1),
                            **({"calendar": cal_name} if cal_name else {}),
                        },
                    ))
    _save_seen(config, runtime, state_key, "seen", "_seen", seen)
    _save_seen(config, runtime, state_key, "soon_seen", "_soon_seen", starting_soon_seen)
    return events


@plugin.action("caldav.add_event",
               description="Create a new calendar event via CalDAV",
               expects={"summary": "string", "start": "datetime", "end": "datetime",
                        "calendar?": "string"}, execution_contract=_EXTERNAL_MUTATION)
def add_event(plugin_config: dict, action: ActionInvocation, _runtime) -> ActionResult:
    caldav = importlib.import_module("caldav")
    args = action.args
    url, username, password = _creds(plugin_config)
    with caldav.DAVClient(url=url, username=username, password=password) as client:
        principal = client.principal()
        cal = _get_calendar(principal, str(args.get("calendar", plugin_config.get("default_calendar", "personal"))))
        event = cal.save_event(
            dtstart=datetime.fromisoformat(str(args["start"])),
            dtend=datetime.fromisoformat(str(args["end"])),
            summary=str(args["summary"]),
        )
        uid = str(event.icalendar_component.get("uid", ""))
    return ActionResult(ok=True, code="caldav.add_event", outputs={"uid": uid})


@plugin.action("caldav.add_todo",
               description="Create a new todo/task via CalDAV",
               expects={"summary": "string", "due": "datetime", "calendar?": "string"},
               execution_contract=_EXTERNAL_MUTATION)
def add_todo(plugin_config: dict, action: ActionInvocation, _runtime) -> ActionResult:
    caldav = importlib.import_module("caldav")
    args = action.args
    url, username, password = _creds(plugin_config)
    with caldav.DAVClient(url=url, username=username, password=password) as client:
        principal = client.principal()
        cal = _get_calendar(principal, str(args.get("calendar", plugin_config.get("default_calendar", "personal"))))
        todo = cal.save_todo(
            summary=str(args["summary"]),
            due=datetime.fromisoformat(str(args["due"])),
        )
        uid = str(todo.icalendar_component.get("uid", ""))
    return ActionResult(ok=True, code="caldav.add_todo", outputs={"uid": uid})


@plugin.action("caldav.complete_todo",
               description="Mark a CalDAV todo as completed by UID",
               expects={"uid": "string", "calendar?": "string"},
               execution_contract=_EXTERNAL_MUTATION)
def complete_todo(plugin_config: dict, action: ActionInvocation, _runtime) -> ActionResult:
    caldav = importlib.import_module("caldav")
    args = action.args
    url, username, password = _creds(plugin_config)
    with caldav.DAVClient(url=url, username=username, password=password) as client:
        principal = client.principal()
        cal = _get_calendar(principal, str(args.get("calendar", plugin_config.get("default_calendar", "personal"))))
        uid = str(args["uid"])
        for item in cal.todos():
            if str(item.icalendar_component.get("uid", "")) == uid:
                item.complete()
                return ActionResult(ok=True, code="caldav.complete_todo", outputs={"uid": uid})
    return ActionResult(ok=False, code="caldav.complete_todo.not_found",
                        message=f"todo uid {args['uid']} not found")


def _load_seen(
    config: dict[str, Any],
    runtime: Any | None,
    state_key: str,
    db_key: str,
    fallback_key: str,
) -> set[str]:
    db = getattr(runtime, 'db', None)
    if db is not None:
        value = db.get_plugin_state('caldav.agenda', f'{state_key}:{db_key}', [])
        if isinstance(value, list):
            return {str(item) for item in value}
        return set()
    return config.setdefault(fallback_key, set())


def _save_seen(
    config: dict[str, Any],
    runtime: Any | None,
    state_key: str,
    db_key: str,
    fallback_key: str,
    seen: set[str],
) -> None:
    db = getattr(runtime, 'db', None)
    if db is not None:
        db.set_plugin_state('caldav.agenda', f'{state_key}:{db_key}', sorted(seen))
    else:
        config[fallback_key] = seen


def register(registry: Registry, config: dict[str, Any] | None = None) -> None:
    plugin.register_all(registry, config)


def _creds(config: dict) -> tuple[str, str, str]:
    return str(config["url"]), str(config["username"]), str(config["password"])


def _get_calendar(principal, name: str):
    for cal in principal.calendars():
        if getattr(cal, "name", "") == name:
            return cal
    cals = principal.calendars()
    if cals:
        return cals[0]
    raise ValueError(f"no calendar found matching {name!r}")


def _to_utc(dt) -> datetime:
    if isinstance(dt, datetime):
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    # date-only value → midnight UTC
    return datetime(dt.year, dt.month, dt.day, tzinfo=timezone.utc)
