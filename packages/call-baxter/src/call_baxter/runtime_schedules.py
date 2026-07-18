from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from .config import RuntimeFileConfig
from .runtime_leases import LeaseHeartbeat
from .runtime_events import EventBus
from .store.db import Database


@dataclass
class ScheduleManager:
    config: RuntimeFileConfig
    db: Database
    events: EventBus

    def sync_schedules(self) -> list[dict[str, Any]]:
        return self.sync_config(self.config)

    def sync_config(self, config: RuntimeFileConfig) -> list[dict[str, Any]]:
        """Reconcile all schedule rows in one database transaction."""
        self.db.sync_schedules(
            [
                {
                    'name': schedule.name,
                    'poller': schedule.poller,
                    'interval_seconds': schedule.interval_seconds,
                    'enabled': schedule.enabled,
                    'config': schedule.config,
                }
                for schedule in config.schedules
            ]
        )
        return self.db.list_schedules()

    def run_due_schedules(self) -> list[dict[str, Any]]:
        self.run_retention_cleanup()
        now_iso = self.db.now()
        due = self.db.due_schedules(now_iso)
        results: list[dict[str, Any]] = []
        for schedule in due:
            if self._backoff_active(schedule["name"]):
                continue
            claim_now_iso = self.db.now()
            lease_seconds = self._execution_lease_seconds(schedule)
            claim_token = self.db.try_claim_schedule(
                schedule["name"],
                now_iso=claim_now_iso,
                lease_seconds=lease_seconds,
            )
            if claim_token is None:
                continue
            run_result: dict[str, Any]
            heartbeat = LeaseHeartbeat(
                lambda: self.db.renew_schedule_claim(
                    schedule["name"],
                    claim_token,
                    lease_seconds=lease_seconds,
                ),
                self._execution_heartbeat_seconds(schedule, lease_seconds),
            )
            execution_failed = False
            try:
                with heartbeat:
                    run = self.events.run_poller(schedule["poller"], schedule["config"])
                run_result = {
                        "name": schedule["name"],
                        "poller": schedule["poller"],
                        "emitted_refs": run.emitted_refs,
                    }
            except Exception as exc:
                execution_failed = True
                run_result = {
                    "name": schedule["name"],
                    "poller": schedule["poller"],
                    "error": str(exc),
                }
            finished = self.db.finish_schedule_run(schedule["name"], claim_token)
            if heartbeat.lost or not finished:
                run_result.pop("emitted_refs", None)
                run_result["error"] = "schedule execution lease lost before completion"
            else:
                if execution_failed:
                    self._set_error_backoff(schedule)
                else:
                    self.db.set_plugin_state(
                        "system.schedule_backoff", schedule["name"], None
                    )
                if heartbeat.last_error is not None:
                    run_result["lease_heartbeat_warning"] = (
                        f"{type(heartbeat.last_error).__name__}: {heartbeat.last_error}"
                    )
            results.append(run_result)
        return results

    @staticmethod
    def _execution_lease_seconds(schedule: dict[str, Any]) -> float:
        configured = schedule["config"].get("execution_lease_seconds")
        if configured is not None:
            return max(1.0, float(configured))
        return max(300.0, float(schedule["interval_seconds"]) * 2.0)

    @staticmethod
    def _execution_heartbeat_seconds(
        schedule: dict[str, Any], lease_seconds: float
    ) -> float:
        configured = schedule["config"].get("execution_heartbeat_seconds")
        default = min(30.0, lease_seconds / 3.0)
        if configured is None:
            return max(0.05, default)
        return max(0.05, min(float(configured), lease_seconds / 3.0))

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
