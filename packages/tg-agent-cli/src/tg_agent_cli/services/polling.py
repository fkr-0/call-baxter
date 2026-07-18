from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

from ..api.client import TelegramBotApi
from ..domain.models import PollHookEvent, PollRunRecord, PollScheduleRecord
from ..ingest.normalize import MediaPolicy, ingest_update
from ..refs import make_update_ref
from ..store.db import Database
from .parsing import parse_dt, parse_json_field, validate_limit
from .leases import LeaseHeartbeat

PollHook = Callable[[PollHookEvent], None]


def _update_id(update: dict[str, object]) -> int | None:
    value = update.get('update_id')
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return None
    return None


class HookRegistry:
    def __init__(self) -> None:
        self._hooks: dict[str, PollHook] = {'noop': lambda event: None}

    def register(self, name: str, hook: PollHook) -> None:
        if name in self._hooks:
            raise ValueError(f'duplicate polling hook registered: {name}')
        self._hooks[name] = hook

    def names(self) -> list[str]:
        return sorted(self._hooks)

    def emit(self, hook_names: list[str], event: PollHookEvent) -> None:
        self.validate_names(hook_names)
        for name in hook_names:
            self._hooks[name](event)

    def validate_names(self, hook_names: list[str]) -> None:
        unknown = sorted({name for name in hook_names if name not in self._hooks})
        if unknown:
            raise ValueError(f'unknown polling hook(s): {", ".join(unknown)}')


class PollingService:
    def __init__(
        self,
        db: Database,
        api: TelegramBotApi,
        *,
        hook_registry: HookRegistry | None = None,
        bot_ref: str = 'bot:main',
        media_policy: MediaPolicy | None = None,
    ) -> None:
        self.db = db
        self.api = api
        self.hook_registry = hook_registry or HookRegistry()
        self.bot_ref = bot_ref
        self.media_policy = media_policy or MediaPolicy()

    def _record_failed_update(
        self,
        update: dict[str, object],
        error: Exception,
        *,
        source: str,
    ) -> str:
        """Persist a poison update so polling can acknowledge it without losing diagnostics."""
        bot_id = self.db.ensure_bot(self.bot_ref)
        update_id = _update_id(update)
        ref = make_update_ref(update_id if update_id is not None else f'failed-{self.db.now()}')
        update_type = next((key for key in update if key != 'update_id'), 'unknown')
        now = self.db.now()
        existing = None
        if update_id is not None:
            existing = self.db.query_one(
                'SELECT id FROM tg_updates WHERE bot_id = ? AND update_id = ?',
                (bot_id, update_id),
            )
        values = (
            ref,
            source,
            update_type,
            'error',
            json.dumps(update),
            now,
            now,
            f'{type(error).__name__}: {error}',
        )
        if existing is None:
            self.db.execute(
                """
                INSERT INTO tg_updates (
                  bot_id, update_id, ref, source, update_type, status,
                  raw_update, received_at, processed_at, error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (bot_id, update_id, *values),
            )
        else:
            self.db.execute(
                """
                UPDATE tg_updates
                SET ref = ?, source = ?, update_type = ?, status = ?, raw_update = ?,
                    received_at = ?, processed_at = ?, error = ?
                WHERE id = ?
                """,
                (*values, int(existing['id'])),
            )
        return ref

    def create_schedule(
        self,
        *,
        name: str,
        interval_seconds: int,
        timeout_seconds: int = 20,
        limit: int = 100,
        allowed_updates: list[str] | None = None,
        hook_names: list[str] | None = None,
        source: str = 'poll',
        enabled: bool = True,
    ) -> PollScheduleRecord:
        self._validate_poll_settings(
            interval_seconds=interval_seconds,
            timeout_seconds=timeout_seconds,
            limit=limit,
        )
        if not name.strip():
            raise ValueError('poll schedule name must not be empty')
        self.hook_registry.validate_names(hook_names or [])
        now = self.db.now()
        next_run_at = now
        self.db.execute(
            """
            INSERT INTO tg_poll_schedules (
              name, enabled, interval_seconds, timeout_seconds, limit_count,
              allowed_updates, hook_names, source, last_offset, last_run_at,
              next_run_at, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(name) DO UPDATE SET
              enabled=excluded.enabled,
              interval_seconds=excluded.interval_seconds,
              timeout_seconds=excluded.timeout_seconds,
              limit_count=excluded.limit_count,
              allowed_updates=excluded.allowed_updates,
              hook_names=excluded.hook_names,
              source=excluded.source,
              next_run_at=excluded.next_run_at,
              updated_at=excluded.updated_at
            """,
            (
                name,
                1 if enabled else 0,
                interval_seconds,
                timeout_seconds,
                limit,
                json.dumps(allowed_updates or []),
                json.dumps(hook_names or []),
                source,
                None,
                None,
                next_run_at,
                now,
                now,
            ),
        )
        return self.get_schedule(name)

    def list_schedules(self) -> list[PollScheduleRecord]:
        rows = self.db.query_all(
            """
            SELECT name, enabled, interval_seconds, timeout_seconds, limit_count,
                   allowed_updates, hook_names, source, last_offset, last_run_at, next_run_at
            FROM tg_poll_schedules
            ORDER BY name ASC
            """
        )
        return [
            PollScheduleRecord(
                name=row['name'],
                enabled=bool(row['enabled']),
                interval_seconds=row['interval_seconds'],
                timeout_seconds=row['timeout_seconds'],
                limit=row['limit_count'],
                allowed_updates=parse_json_field(row['allowed_updates'], field_name='allowed_updates', record_ref=row['name'], default=[]),
                hook_names=parse_json_field(row['hook_names'], field_name='hook_names', record_ref=row['name'], default=[]),
                source=row['source'],
                last_offset=row['last_offset'],
                last_run_at=parse_dt(row['last_run_at']),
                next_run_at=parse_dt(row['next_run_at']),
            )
            for row in rows
        ]

    def get_schedule(self, name: str) -> PollScheduleRecord:
        row = self.db.query_one(
            """
            SELECT name, enabled, interval_seconds, timeout_seconds, limit_count,
                   allowed_updates, hook_names, source, last_offset, last_run_at, next_run_at
            FROM tg_poll_schedules
            WHERE name = ?
            """,
            (name,),
        )
        if row is None:
            raise KeyError(name)
        return PollScheduleRecord(
            name=row['name'],
            enabled=bool(row['enabled']),
            interval_seconds=row['interval_seconds'],
            timeout_seconds=row['timeout_seconds'],
            limit=row['limit_count'],
            allowed_updates=parse_json_field(row['allowed_updates'], field_name='allowed_updates', record_ref=row['name'], default=[]),
            hook_names=parse_json_field(row['hook_names'], field_name='hook_names', record_ref=row['name'], default=[]),
            source=row['source'],
            last_offset=row['last_offset'],
            last_run_at=parse_dt(row['last_run_at']),
            next_run_at=parse_dt(row['next_run_at']),
        )

    def run_once(
        self,
        *,
        schedule_name: str | None = None,
        offset: int | None = None,
        timeout_seconds: int = 20,
        limit: int = 100,
        allowed_updates: list[str] | None = None,
        source: str = 'poll',
        hook_names: list[str] | None = None,
    ) -> PollRunRecord:
        started_at = self.db.now()
        run_row_id, run_ref = self.db.record_poll_run(schedule_name, started_at)
        try:
            self._validate_poll_settings(
                interval_seconds=None,
                timeout_seconds=timeout_seconds,
                limit=limit,
            )
            self.hook_registry.validate_names(hook_names or [])
            updates = self.api.get_updates(
                offset=offset,
                limit=limit,
                timeout=timeout_seconds,
                allowed_updates=allowed_updates,
            )
            update_refs: list[str] = []
            errors: list[str] = []
            for update in updates:
                try:
                    update_refs.append(
                        ingest_update(
                            self.db,
                            bot_ref=self.bot_ref,
                            source=source,
                            update=update,
                            api=self.api,
                            media_policy=self.media_policy,
                        )
                    )
                except Exception as exc:
                    update_refs.append(self._record_failed_update(update, exc, source=source))
                    update_id = update.get('update_id', 'unknown')
                    errors.append(f'update {update_id}: {type(exc).__name__}: {exc}')
            max_update_id = max(
                (value for update in updates if (value := _update_id(update)) is not None),
                default=None,
            )
            event = PollHookEvent(
                schedule_name=schedule_name or 'manual',
                run_ref=run_ref,
                update_refs=update_refs,
                updates=updates,
            )
            try:
                self.hook_registry.emit(hook_names or [], event)
            except Exception as exc:
                errors.append(f'hook: {type(exc).__name__}: {exc}')
            finished_at = self.db.now()
            ok = not errors
            error = '; '.join(errors) if errors else None
            self.db.execute(
                'UPDATE tg_poll_runs SET ok = ?, update_refs = ?, processed_count = ?, finished_at = ?, error = ? WHERE id = ?',
                (1 if ok else 0, json.dumps(update_refs), len(update_refs), finished_at, error, run_row_id),
            )
            return PollRunRecord(
                ref=run_ref,
                schedule_name=schedule_name,
                ok=ok,
                update_refs=update_refs,
                processed_count=len(update_refs),
                max_update_id=max_update_id,
                started_at=parse_dt(started_at),
                finished_at=parse_dt(finished_at),
                error=error,
            )
        except Exception as exc:
            finished_at = self.db.now()
            self.db.execute(
                'UPDATE tg_poll_runs SET ok = ?, error = ?, finished_at = ? WHERE id = ?',
                (0, str(exc), finished_at, run_row_id),
            )
            return PollRunRecord(
                ref=run_ref,
                schedule_name=schedule_name,
                ok=False,
                started_at=parse_dt(started_at),
                finished_at=parse_dt(finished_at),
                error=str(exc),
            )

    def run_due_schedules(self, now: datetime | None = None) -> list[PollRunRecord]:
        current = now or datetime.now(timezone.utc)
        rows = self.db.query_all(
            'SELECT name, enabled, interval_seconds, timeout_seconds, limit_count, allowed_updates, hook_names, source, last_offset, next_run_at FROM tg_poll_schedules WHERE enabled = 1'
        )
        results: list[PollRunRecord] = []
        for row in rows:
            next_run_at = parse_dt(row['next_run_at'])
            if next_run_at is not None and next_run_at > current:
                continue
            lease_seconds = self._poll_schedule_lease_seconds(row)
            claim_time = current if now is not None else datetime.now(timezone.utc)
            claim_token = self.db.try_claim_poll_schedule(
                str(row['name']),
                now_iso=claim_time.isoformat(),
                lease_seconds=lease_seconds,
            )
            if claim_token is None:
                continue
            allowed_updates = parse_json_field(row['allowed_updates'], field_name='allowed_updates', record_ref=row['name'], default=[])
            hook_names = parse_json_field(row['hook_names'], field_name='hook_names', record_ref=row['name'], default=[])
            offset = row['last_offset']
            heartbeat = LeaseHeartbeat(
                lambda: self.db.renew_poll_schedule_claim(
                    str(row['name']),
                    claim_token,
                    lease_seconds=lease_seconds,
                ),
                self._poll_schedule_heartbeat_seconds(lease_seconds),
            )
            try:
                with heartbeat:
                    run = self.run_once(
                        schedule_name=row['name'],
                        offset=offset,
                        timeout_seconds=row['timeout_seconds'],
                        limit=row['limit_count'],
                        allowed_updates=allowed_updates,
                        source=row['source'],
                        hook_names=hook_names,
                    )
            except Exception:
                self.db.release_poll_schedule(str(row['name']), claim_token)
                raise
            new_offset = offset
            if run.max_update_id is not None:
                new_offset = run.max_update_id + 1
            completion_time = current if now is not None else datetime.now(timezone.utc)
            next_time = completion_time + timedelta(seconds=row['interval_seconds'])
            finished_at = self.db.now()
            finished = self.db.finish_poll_schedule(
                str(row['name']),
                claim_token,
                last_offset=new_offset,
                last_run_at=finished_at,
                next_run_at=next_time.isoformat(),
            )
            if heartbeat.lost or not finished:
                error = 'poll schedule execution lease lost before completion'
                self.db.execute(
                    'UPDATE tg_poll_runs SET ok = 0, error = ? WHERE ref = ?',
                    (error, run.ref),
                )
                run = run.model_copy(update={'ok': False, 'error': error})
            results.append(run)
        return results

    @staticmethod
    def _poll_schedule_lease_seconds(row: Any) -> float:
        return max(
            300.0,
            float(row['interval_seconds']) * 2.0,
            float(row['timeout_seconds']) + 60.0,
        )

    @staticmethod
    def _poll_schedule_heartbeat_seconds(lease_seconds: float) -> float:
        return max(0.05, min(30.0, lease_seconds / 3.0))

    @staticmethod
    def _validate_poll_settings(
        *,
        interval_seconds: int | None,
        timeout_seconds: int,
        limit: int,
    ) -> None:
        if interval_seconds is not None and interval_seconds <= 0:
            raise ValueError('poll interval_seconds must be greater than zero')
        if timeout_seconds < 0:
            raise ValueError('poll timeout_seconds must not be negative')
        if not 1 <= limit <= 100:
            raise ValueError('poll limit must be between 1 and 100')

    def list_runs(self, schedule_name: str | None = None, limit: int = 50) -> list[PollRunRecord]:
        validate_limit(limit)
        sql = 'SELECT ref, schedule_name, ok, update_refs, processed_count, started_at, finished_at, error FROM tg_poll_runs'
        params: list[object] = []
        if schedule_name:
            sql += ' WHERE schedule_name = ?'
            params.append(schedule_name)
        sql += ' ORDER BY started_at DESC LIMIT ?'
        params.append(limit)
        rows = self.db.query_all(sql, tuple(params))
        return [
            PollRunRecord(
                ref=row['ref'],
                schedule_name=row['schedule_name'],
                ok=bool(row['ok']),
                update_refs=parse_json_field(row['update_refs'], field_name='update_refs', record_ref=row['ref'], default=[]),
                processed_count=row['processed_count'],
                max_update_id=None,
                started_at=parse_dt(row['started_at']),
                finished_at=parse_dt(row['finished_at']),
                error=row['error'],
            )
            for row in rows
        ]
