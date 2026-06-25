from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from ..api.client import TelegramBotApi
from ..domain.models import PollHookEvent, PollRunRecord, PollScheduleRecord
from ..ingest.normalize import MediaPolicy, ingest_update
from ..refs import make_action_ref
from ..store.db import Database
from .parsing import parse_dt, parse_json_field

PollHook = Callable[[PollHookEvent], None]


class HookRegistry:
    def __init__(self) -> None:
        self._hooks: dict[str, PollHook] = {'noop': lambda event: None}

    def register(self, name: str, hook: PollHook) -> None:
        self._hooks[name] = hook

    def names(self) -> list[str]:
        return sorted(self._hooks)

    def emit(self, hook_names: list[str], event: PollHookEvent) -> None:
        for name in hook_names:
            hook = self._hooks.get(name)
            if hook is not None:
                hook(event)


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
        run_row_id = self.db.execute(
            'INSERT INTO tg_poll_runs (ref, schedule_name, ok, update_refs, processed_count, started_at) VALUES (?, ?, ?, ?, ?, ?)',
            ('pending', schedule_name, 0, json.dumps([]), 0, started_at),
        )
        run_ref = make_action_ref(f'poll-{run_row_id}')
        self.db.execute('UPDATE tg_poll_runs SET ref = ? WHERE id = ?', (run_ref, run_row_id))
        try:
            updates = self.api.get_updates(
                offset=offset,
                limit=limit,
                timeout=timeout_seconds,
                allowed_updates=allowed_updates,
            )
            update_refs = [
                ingest_update(
                    self.db,
                    bot_ref=self.bot_ref,
                    source=source,
                    update=update,
                    api=self.api,
                    media_policy=self.media_policy,
                )
                for update in updates
            ]
            max_update_id = max((int(update['update_id']) for update in updates if 'update_id' in update), default=None)
            event = PollHookEvent(
                schedule_name=schedule_name or 'manual',
                run_ref=run_ref,
                update_refs=update_refs,
                updates=updates,
            )
            self.hook_registry.emit(hook_names or [], event)
            finished_at = self.db.now()
            self.db.execute(
                'UPDATE tg_poll_runs SET ok = ?, update_refs = ?, processed_count = ?, finished_at = ? WHERE id = ?',
                (1, json.dumps(update_refs), len(update_refs), finished_at, run_row_id),
            )
            return PollRunRecord(
                ref=run_ref,
                schedule_name=schedule_name,
                ok=True,
                update_refs=update_refs,
                processed_count=len(update_refs),
                max_update_id=max_update_id,
                started_at=parse_dt(started_at),
                finished_at=parse_dt(finished_at),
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
            allowed_updates = parse_json_field(row['allowed_updates'], field_name='allowed_updates', record_ref=row['name'], default=[])
            hook_names = parse_json_field(row['hook_names'], field_name='hook_names', record_ref=row['name'], default=[])
            offset = row['last_offset']
            run = self.run_once(
                schedule_name=row['name'],
                offset=offset,
                timeout_seconds=row['timeout_seconds'],
                limit=row['limit_count'],
                allowed_updates=allowed_updates,
                source=row['source'],
                hook_names=hook_names,
            )
            new_offset = offset
            if run.max_update_id is not None:
                new_offset = run.max_update_id + 1
            next_time = current + timedelta(seconds=row['interval_seconds'])
            self.db.execute(
                'UPDATE tg_poll_schedules SET last_offset = ?, last_run_at = ?, next_run_at = ?, updated_at = ? WHERE name = ?',
                (new_offset, self.db.now(), next_time.isoformat(), self.db.now(), row['name']),
            )
            results.append(run)
        return results

    def list_runs(self, schedule_name: str | None = None, limit: int = 50) -> list[PollRunRecord]:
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
