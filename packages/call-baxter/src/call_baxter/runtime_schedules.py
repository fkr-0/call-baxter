from __future__ import annotations

from dataclasses import dataclass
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
            self.db.upsert_schedule(schedule.name, schedule.poller, schedule.interval_seconds, schedule.enabled, schedule.config)
        return self.db.list_schedules()

    def run_due_schedules(self) -> list[dict[str, Any]]:
        due = self.db.due_schedules(self.db.now())
        results: list[dict[str, Any]] = []
        for schedule in due:
            try:
                run = self.events.run_poller(schedule['poller'], schedule['config'])
                self.db.mark_schedule_run(schedule['name'])
                results.append({'name': schedule['name'], 'poller': schedule['poller'], 'emitted_refs': run.emitted_refs})
            except Exception as exc:
                self.db.mark_schedule_run(schedule['name'])
                results.append({'name': schedule['name'], 'poller': schedule['poller'], 'error': str(exc)})
        return results
