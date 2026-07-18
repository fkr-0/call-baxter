from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from .config import RuntimeFileConfig
from .runtime_events import EventBus
from .store.db import Database


@dataclass
class ScheduleManager:
    config: RuntimeFileConfig
    db: Database
    events: EventBus

    def sync_schedules(self) -> list[dict[str, Any]]:
        for schedule in self.config.schedules:
            self.db.upsert_schedule(
                schedule.name,
                schedule.poller,
                schedule.interval_seconds,
                schedule.enabled,
                schedule.config,
            )
        return self.db.list_schedules()

    def run_due_schedules(self) -> list[dict[str, Any]]:
        self.run_retention_cleanup()
        due = self.db.due_schedules(self.db.now())
        results: list[dict[str, Any]] = []
        for schedule in due:
            if self._backoff_active(schedule["name"]):
                continue
            try:
                run = self.events.run_poller(schedule["poller"], schedule["config"])
                self.db.mark_schedule_run(schedule["name"])
                self.db.set_plugin_state("system.schedule_backoff", schedule["name"], None)
                results.append(
                    {
                        "name": schedule["name"],
                        "poller": schedule["poller"],
                        "emitted_refs": run.emitted_refs,
                    }
                )
            except Exception as exc:
                self.db.mark_schedule_run(schedule["name"])
                self._set_error_backoff(schedule)
                results.append(
                    {"name": schedule["name"], "poller": schedule["poller"], "error": str(exc)}
                )
        return results

    def _backoff_active(self, schedule_name: str) -> bool:
        until_iso = self.db.get_plugin_state("system.schedule_backoff", schedule_name)
        if not isinstance(until_iso, str):
            return False
        until = datetime.fromisoformat(until_iso)
        if until.tzinfo is None:
            until = until.replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc) < until

    def _set_error_backoff(self, schedule: dict[str, Any]) -> None:
        seconds = float(schedule["config"].get("error_backoff_seconds", 0.0))
        if seconds <= 0:
            return
        until = datetime.now(timezone.utc) + timedelta(seconds=seconds)
        self.db.set_plugin_state(
            "system.schedule_backoff",
            schedule["name"],
            until.isoformat(),
        )

    def run_retention_cleanup(self, *, force: bool = False) -> dict[str, int] | None:
        retention = self.config.retention
        if not retention.enabled:
            return None
        now_iso = self.db.now()
        if not force:
            last_cleanup_at = self.db.get_plugin_state("system.retention", "last_cleanup_at")
            if isinstance(last_cleanup_at, str) and not _interval_elapsed(
                last_cleanup_at,
                now_iso,
                retention.cleanup_interval_seconds,
            ):
                return None
        result = self.db.prune_history(
            now_iso=now_iso,
            event_retention_days=retention.events_days,
            action_retention_days=retention.actions_days,
        )
        self.db.set_plugin_state("system.retention", "last_cleanup_at", now_iso)
        return result


def _interval_elapsed(last_iso: str, now_iso: str, interval_seconds: int) -> bool:
    last = datetime.fromisoformat(last_iso)
    now = datetime.fromisoformat(now_iso)
    if last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return (now - last).total_seconds() >= interval_seconds
