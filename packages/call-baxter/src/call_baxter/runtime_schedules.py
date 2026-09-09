from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import importlib
import os
from pathlib import Path
from typing import Any, Iterator

from .config import RuntimeFileConfig
from .runtime_leases import LeaseHeartbeat
from .runtime_events import EventBus
from .store.db import Database


SCHEDULER_WRITER_ENV = "CALL_BAXTER_SCHEDULER_WRITER"
SCHEDULER_WRITERS = frozenset({"python", "rust"})
RUST_SCHEDULER_CUTOVER_ACK_ENV = "CALL_BAXTER_RUST_SCHEDULER_CUTOVER_ACK"
RUST_SCHEDULER_CUTOVER_ACK = "rust-baxter-scheduler-cutover/1"


class SchedulerWriterDelegated(RuntimeError):
    """The Python scheduler was asked to mutate state after ownership moved to Rust."""


class SchedulerWriterConflict(RuntimeError):
    """Another scheduler process currently owns the durable scheduler writer lock."""


def scheduler_writer_mode() -> str:
    value = os.getenv(SCHEDULER_WRITER_ENV, "python").strip().casefold()
    if value not in SCHEDULER_WRITERS:
        expected = ", ".join(sorted(SCHEDULER_WRITERS))
        raise ValueError(f"{SCHEDULER_WRITER_ENV} must be one of: {expected}")
    if value == "rust" and os.getenv(RUST_SCHEDULER_CUTOVER_ACK_ENV) != RUST_SCHEDULER_CUTOVER_ACK:
        raise ValueError(
            f"{SCHEDULER_WRITER_ENV}=rust requires explicit "
            f"{RUST_SCHEDULER_CUTOVER_ACK_ENV}={RUST_SCHEDULER_CUTOVER_ACK}"
        )
    return value


@contextmanager
def exclusive_scheduler_writer_lock(path: Path) -> Iterator[None]:
    """Hold the cross-process scheduler writer fence for one Python mutation window.

    Rust Baxter uses an advisory exclusive lock on the same sidecar path for its entire daemon
    lifetime. Python intentionally takes the lock around schedule reconciliation and a complete due
    run (including poller execution), so Rust cannot cut over while a Python schedule mutation or
    owned execution is still in progress.
    """

    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+b")
    try:
        if os.name == "nt":
            msvcrt = importlib.import_module("msvcrt")
            locking = getattr(msvcrt, "locking")
            lock_nonblocking = getattr(msvcrt, "LK_NBLCK")

            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            try:
                locking(handle.fileno(), lock_nonblocking, 1)
            except OSError as exc:
                raise SchedulerWriterConflict(
                    f"scheduler writer lock is already held: {path}"
                ) from exc
        else:
            import fcntl

            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise SchedulerWriterConflict(
                    f"scheduler writer lock is already held: {path}"
                ) from exc
        yield
    finally:
        try:
            if os.name == "nt":
                msvcrt = importlib.import_module("msvcrt")
                locking = getattr(msvcrt, "locking")
                unlock = getattr(msvcrt, "LK_UNLCK")

                handle.seek(0)
                try:
                    locking(handle.fileno(), unlock, 1)
                except OSError:
                    pass
            else:
                import fcntl

                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
        finally:
            handle.close()


@dataclass
class ScheduleManager:
    config: RuntimeFileConfig
    db: Database
    events: EventBus

    @property
    def writer_mode(self) -> str:
        return scheduler_writer_mode()

    @property
    def python_writer_enabled(self) -> bool:
        return self.writer_mode == "python"

    @property
    def cutover_ack(self) -> str | None:
        return RUST_SCHEDULER_CUTOVER_ACK if self.writer_mode == "rust" else None

    @property
    def writer_lock_path(self) -> Path | None:
        database_path = getattr(self.db, "path", None)
        if database_path is None:
            return None
        path = Path(database_path)
        return path.with_name(f"{path.name}.scheduler-writer.lock")

    @contextmanager
    def python_writer_guard(self) -> Iterator[None]:
        if not self.python_writer_enabled:
            raise SchedulerWriterDelegated(
                f"scheduler durable writes are delegated to {self.writer_mode!r}; "
                "Python scheduler mutation is disabled"
            )
        lock_path = self.writer_lock_path
        if lock_path is None:
            # Unit-level duck-typed Database doubles have no durable path and therefore no
            # cross-process writer to fence. Production Database always exposes a real path.
            yield
            return
        with exclusive_scheduler_writer_lock(lock_path):
            yield

    def sync_schedules(self) -> list[dict[str, Any]]:
        return self.sync_config(self.config)

    def sync_config(self, config: RuntimeFileConfig) -> list[dict[str, Any]]:
        """Reconcile all schedule rows in one database transaction under Python writer authority."""
        with self.python_writer_guard():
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
        try:
            with self.python_writer_guard():
                return self._run_due_schedules_unlocked()
        except SchedulerWriterConflict:
            # Another Python tick or the Rust scheduler owns the cross-process fence.
            # Match the historical claim-contention behavior: no work was acquired.
            return []

    def _run_due_schedules_unlocked(self) -> list[dict[str, Any]]:
        self._run_retention_cleanup_unlocked()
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
        try:
            with self.python_writer_guard():
                return self._run_retention_cleanup_unlocked(force=force)
        except SchedulerWriterConflict:
            return None

    def _run_retention_cleanup_unlocked(
        self, *, force: bool = False
    ) -> dict[str, int] | None:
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
