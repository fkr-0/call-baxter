from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Lock
from typing import Any, Iterator
from uuid import uuid4

from ..refs import make_action_ref, make_event_ref, make_ingress_ref


_SCHEMA_INIT_LOCK = Lock()
RateLimitSnapshot = dict[tuple[str, str], tuple[str, int]]
ACTION_EVIDENCE_FINGERPRINT_VERSION = 'action-evidence-fingerprint/1'
ACTION_EVIDENCE_LEGACY_UNBOUND_VERSION = 'action-evidence-fingerprint/legacy-unbound/1'


@dataclass(frozen=True)
class RateLimitDecision:
    allowed: bool
    count_before: int
    count: int
    limit: int
    window_start: str
    window_seconds: int


def _enable_wal(conn: sqlite3.Connection) -> None:
    for attempt in range(20):
        try:
            conn.execute('PRAGMA journal_mode = WAL')
            return
        except sqlite3.OperationalError as exc:
            if 'locked' not in str(exc).casefold() or attempt == 19:
                raise
            time.sleep(0.05)


class Database:
    CURRENT_SCHEMA_VERSION = 9

    def __init__(self, database_url: str | Path):
        self.path = Path(database_url).expanduser().resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA busy_timeout = 5000')
        conn.execute('PRAGMA foreign_keys = ON')
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_schema(self) -> None:
        schema = Path(__file__).with_name('schema.sql').read_text(encoding='utf-8')
        with _SCHEMA_INIT_LOCK:
            with self.connect() as conn:
                _enable_wal(conn)
                version_row = conn.execute('PRAGMA user_version').fetchone()
                existing_version = int(version_row[0]) if version_row is not None else 0
                if existing_version > self.CURRENT_SCHEMA_VERSION:
                    raise RuntimeError(
                        f'database schema version {existing_version} is newer than supported '
                        f'version {self.CURRENT_SCHEMA_VERSION}'
                    )
                self._ensure_column(
                    conn,
                    table='events',
                    column='rule_set_fingerprint',
                    declaration='TEXT',
                )
                self._ensure_column(
                    conn,
                    table='events',
                    column='policy_evaluator_version',
                    declaration='TEXT',
                )
                self._ensure_column(
                    conn,
                    table='actions',
                    column='event_ref',
                    declaration='TEXT REFERENCES events(ref) ON DELETE SET NULL',
                )
                self._ensure_column(
                    conn,
                    table='actions',
                    column='rule_id',
                    declaration='TEXT',
                )
                self._ensure_column(
                    conn,
                    table='actions',
                    column='action_chain_ref',
                    declaration='TEXT REFERENCES actions(ref) ON DELETE SET NULL',
                )
                self._ensure_column(
                    conn,
                    table='actions',
                    column='rule_action_index',
                    declaration='INTEGER',
                )
                self._ensure_column(
                    conn,
                    table='actions',
                    column='execution_provenance_json',
                    declaration='TEXT',
                )
                self._ensure_column(
                    conn,
                    table='actions',
                    column='action_evidence_fingerprint_version',
                    declaration='TEXT',
                )
                self._ensure_column(
                    conn,
                    table='actions',
                    column='action_evidence_fingerprint',
                    declaration='TEXT',
                )
                self._ensure_column(
                    conn,
                    table='rule_policy_outcomes',
                    column='decision_input_json',
                    declaration='TEXT',
                )
                conn.executescript(schema)
                if existing_version < 8:
                    # Existing schema-v7 attributed rows did not have a result-integrity
                    # fingerprint. Mark that limitation explicitly without synthesizing one.
                    conn.execute(
                        '''
                        UPDATE actions
                        SET action_evidence_fingerprint_version = ?
                        WHERE execution_provenance_json IS NOT NULL
                          AND action_evidence_fingerprint_version IS NULL
                          AND action_evidence_fingerprint IS NULL
                        ''',
                        (ACTION_EVIDENCE_LEGACY_UNBOUND_VERSION,),
                    )
                conn.execute(f'PRAGMA user_version = {self.CURRENT_SCHEMA_VERSION}')

    @staticmethod
    def _ensure_column(
        conn: sqlite3.Connection,
        *,
        table: str,
        column: str,
        declaration: str,
    ) -> None:
        table_row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (table,),
        ).fetchone()
        if table_row is None:
            return
        columns = {str(row['name']) for row in conn.execute(f'PRAGMA table_info({table})')}
        if column not in columns:
            conn.execute(f'ALTER TABLE {table} ADD COLUMN {column} {declaration}')

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> int:
        with self.connect() as conn:
            cur = conn.execute(sql, params)
            return int(cur.lastrowid) if cur.lastrowid is not None else 0

    def query_all(self, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        with self.connect() as conn:
            return list(conn.execute(sql, params).fetchall())

    def query_one(self, sql: str, params: tuple[Any, ...] = ()) -> sqlite3.Row | None:
        with self.connect() as conn:
            return conn.execute(sql, params).fetchone()

    def now(self) -> str:
        return datetime.now(timezone.utc).isoformat()

    def record_ingress_start(
        self,
        ingress_name: str,
        payload: dict[str, Any],
        *,
        reingest_of: str | None = None,
    ) -> str:
        pending_ref = f'pending-{uuid4()}'
        created_at = self.now()
        with self.connect() as conn:
            cursor = conn.execute(
                '''
                INSERT INTO ingress_runs (
                  ref, ingress_name, payload_json, status, created_at, reingest_of
                ) VALUES (?, ?, ?, ?, ?, ?)
                ''',
                (
                    pending_ref,
                    ingress_name,
                    json.dumps(payload),
                    'processing',
                    created_at,
                    reingest_of,
                ),
            )
            if cursor.lastrowid is None:
                raise RuntimeError('ingress insert did not return a row id')
            row_id = int(cursor.lastrowid)
            ref = make_ingress_ref(row_id)
            conn.execute('UPDATE ingress_runs SET ref = ? WHERE id = ?', (ref, row_id))
        return ref

    def finish_ingress_run(
        self,
        ingress_ref: str,
        *,
        status: str,
        result: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                '''
                UPDATE ingress_runs
                SET status = ?, result_json = ?, error = ?, finished_at = ?
                WHERE ref = ?
                ''',
                (
                    status,
                    json.dumps(result) if result is not None else None,
                    error,
                    self.now(),
                    ingress_ref,
                ),
            )

    @staticmethod
    def _ingress_row(row: sqlite3.Row) -> dict[str, Any]:
        result_json = row['result_json']
        return {
            'ref': row['ref'],
            'ingress_name': row['ingress_name'],
            'payload': json.loads(row['payload_json']),
            'status': row['status'],
            'result': json.loads(result_json) if result_json else None,
            'error': row['error'],
            'created_at': row['created_at'],
            'finished_at': row['finished_at'],
            'reingest_of': row['reingest_of'],
        }

    def get_ingress_run(self, ingress_ref: str) -> dict[str, Any] | None:
        row = self.query_one('SELECT * FROM ingress_runs WHERE ref = ?', (ingress_ref,))
        return None if row is None else self._ingress_row(row)

    def list_ingress_runs(
        self,
        *,
        ingress_name: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        if not 1 <= limit <= 500:
            raise ValueError('ingress run limit must be between 1 and 500')
        sql = 'SELECT * FROM ingress_runs'
        params: tuple[Any, ...]
        if ingress_name is not None:
            sql += ' WHERE ingress_name = ?'
            params = (ingress_name,)
        else:
            params = ()
        sql += ' ORDER BY id DESC LIMIT ?'
        params = (*params, limit)
        return [self._ingress_row(row) for row in self.query_all(sql, params)]

    def record_event(
        self,
        source: str,
        kind: str,
        subject_ref: str | None,
        occurred_at: str,
        attrs: dict[str, Any],
        raw_ref: str | None,
        trace_id: str | None,
        cancel_propagation: bool = False,
        rule_set_fingerprint: str | None = None,
        policy_evaluator_version: str | None = None,
        received_at: str | None = None,
    ) -> str:
        pending_ref = f'pending-{uuid4()}'
        receipt_time = received_at or self.now()
        with self.connect() as conn:
            cursor = conn.execute(
                '''
                INSERT INTO events (
                  ref, source, kind, subject_ref, occurred_at, attrs_json,
                  raw_ref, trace_id, cancel_propagation, received_at,
                  rule_set_fingerprint, policy_evaluator_version
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ''',
                (
                    pending_ref,
                    source,
                    kind,
                    subject_ref,
                    occurred_at,
                    json.dumps(attrs),
                    raw_ref,
                    trace_id,
                    1 if cancel_propagation else 0,
                    receipt_time,
                    rule_set_fingerprint,
                    policy_evaluator_version,
                ),
            )
            if cursor.lastrowid is None:
                raise RuntimeError('event insert did not return a row id')
            row_id = int(cursor.lastrowid)
            ref = make_event_ref(row_id)
            conn.execute('UPDATE events SET ref = ? WHERE id = ?', (ref, row_id))
        return ref

    @staticmethod
    def _event_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            'ref': row['ref'],
            'source': row['source'],
            'kind': row['kind'],
            'subject_ref': row['subject_ref'],
            'occurred_at': row['occurred_at'],
            'attrs': json.loads(row['attrs_json']),
            'raw_ref': row['raw_ref'],
            'trace_id': row['trace_id'],
            'cancel_propagation': bool(row['cancel_propagation']),
            'received_at': row['received_at'],
            'rule_set_fingerprint': row['rule_set_fingerprint'],
            'policy_evaluator_version': row['policy_evaluator_version'],
        }

    def get_event(self, event_ref: str) -> dict[str, Any] | None:
        row = self.query_one('SELECT * FROM events WHERE ref = ?', (event_ref,))
        return None if row is None else self._event_row(row)

    def list_events(self, kind: str | None = None) -> list[dict[str, Any]]:
        sql = 'SELECT * FROM events'
        params: tuple[Any, ...] = ()
        if kind is not None:
            sql += ' WHERE kind = ?'
            params = (kind,)
        sql += ' ORDER BY id ASC'
        rows = self.query_all(sql, params)
        return [
            {
                'ref': row['ref'],
                'source': row['source'],
                'kind': row['kind'],
                'subject_ref': row['subject_ref'],
                'occurred_at': row['occurred_at'],
                'attrs': json.loads(row['attrs_json']),
                'cancel_propagation': bool(row['cancel_propagation']),
            }
            for row in rows
        ]

    def record_action(
        self,
        kind: str,
        subject_ref: str | None,
        args: dict[str, Any],
        *,
        event_ref: str | None = None,
        rule_id: str | None = None,
        action_chain_ref: str | None = None,
        rule_action_index: int | None = None,
        execution_provenance: dict[str, Any] | None = None,
    ) -> str:
        pending_ref = f'pending-{uuid4()}'
        with self.connect() as conn:
            cursor = conn.execute(
                '''
                INSERT INTO actions (
                  ref, kind, subject_ref, args_json, status, created_at, event_ref,
                  rule_id, action_chain_ref, rule_action_index, execution_provenance_json,
                  action_evidence_fingerprint_version
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ''',
                (
                    pending_ref,
                    kind,
                    subject_ref,
                    json.dumps(args),
                    'running',
                    self.now(),
                    event_ref,
                    rule_id,
                    action_chain_ref,
                    rule_action_index,
                    (
                        json.dumps(execution_provenance)
                        if execution_provenance is not None
                        else None
                    ),
                    (
                        ACTION_EVIDENCE_FINGERPRINT_VERSION
                        if execution_provenance is not None
                        else None
                    ),
                ),
            )
            if cursor.lastrowid is None:
                raise RuntimeError('action insert did not return a row id')
            row_id = int(cursor.lastrowid)
            ref = make_action_ref(row_id)
            resolved_chain_ref = action_chain_ref
            if resolved_chain_ref is None and rule_id is not None:
                resolved_chain_ref = ref
            conn.execute(
                'UPDATE actions SET ref = ?, action_chain_ref = ? WHERE id = ?',
                (ref, resolved_chain_ref, row_id),
            )
        return ref

    def finish_action(
        self,
        ref: str,
        status: str,
        result: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> None:
        """Persist the final result and bind new attributed evidence to an unkeyed digest.

        The digest is deliberately corruption/drift evidence, not an authenticity proof: a
        database writer that can rewrite history can also recompute an unkeyed SHA-256 value.
        Migrated attributed actions keep a NULL digest behind an explicit legacy-unbound marker,
        so schema migration classifies missing integrity evidence without inventing it.
        """
        with self.connect() as conn:
            conn.execute(
                '''
                UPDATE actions
                SET status = ?, result_json = ?, error = ?, finished_at = ?
                WHERE ref = ?
                ''',
                (
                    status,
                    json.dumps(result) if result is not None else None,
                    error,
                    self.now(),
                    ref,
                ),
            )
            row = conn.execute('SELECT * FROM actions WHERE ref = ?', (ref,)).fetchone()
            if row is None:
                return
            fingerprint = self._action_evidence_fingerprint(conn, row)
            conn.execute(
                'UPDATE actions SET action_evidence_fingerprint = ? WHERE ref = ?',
                (fingerprint, ref),
            )

    def action_evidence_fingerprint_status(self, ref: str) -> str:
        """Return ``valid``, ``mismatch``, or ``legacy_unavailable`` for one action.

        Validation uses a single SQLite read snapshot. Migrated attributed rows carry an explicit
        legacy-unbound marker with a NULL digest so Phase-7 eligibility semantics are preserved
        without inventing integrity. Unattributed rows may have both fields NULL; a provenance-
        bearing row with no marker, a current marker with no digest, or any unsupported/malformed/
        stale pair compares as ``mismatch``.
        """
        with self.connect() as conn:
            conn.execute('BEGIN')
            row = conn.execute('SELECT * FROM actions WHERE ref = ?', (ref,)).fetchone()
            if row is None:
                return 'mismatch'
            version = row['action_evidence_fingerprint_version']
            fingerprint = row['action_evidence_fingerprint']
            if version == ACTION_EVIDENCE_LEGACY_UNBOUND_VERSION and fingerprint is None:
                return 'legacy_unavailable'
            if version is None and fingerprint is None:
                return (
                    'legacy_unavailable'
                    if row['execution_provenance_json'] is None
                    else 'mismatch'
                )
            if (
                version != ACTION_EVIDENCE_FINGERPRINT_VERSION
                or fingerprint is None
            ):
                return 'mismatch'
            expected = self._action_evidence_fingerprint(conn, row)
            if expected is None or str(fingerprint) != expected:
                return 'mismatch'
            return 'valid'

    @staticmethod
    def _action_evidence_fingerprint(
        conn: sqlite3.Connection,
        action_row: sqlite3.Row,
    ) -> str | None:
        """Fingerprint the semantic persisted evidence available when an action completes.

        Covered fields are the full persisted event envelope/provenance, the exact selected-rule
        outcome and decision input authorizing this action, and the action's ref/lineage/kind,
        rendered subject/args, execution provenance, status, complete result, and error. Physical
        row ids and audit timestamps other than the event's replay-significant ``received_at`` are
        excluded. JSON is decoded and re-encoded as UTF-8 with sorted keys and compact separators.
        """
        event_ref = action_row['event_ref']
        rule_id = action_row['rule_id']
        provenance_json = action_row['execution_provenance_json']
        if event_ref is None or rule_id is None or provenance_json is None:
            return None
        event_row = conn.execute(
            'SELECT * FROM events WHERE ref = ?',
            (event_ref,),
        ).fetchone()
        if event_row is None:
            return None
        outcome_rows = conn.execute(
            '''
            SELECT * FROM rule_policy_outcomes
            WHERE event_ref = ? AND rule_id = ? AND outcome = 'selected'
            ORDER BY id ASC
            ''',
            (event_ref, rule_id),
        ).fetchall()
        if len(outcome_rows) != 1:
            return None
        outcome_row = outcome_rows[0]
        try:
            payload = {
                'version': ACTION_EVIDENCE_FINGERPRINT_VERSION,
                'event': {
                    'ref': event_row['ref'],
                    'source': event_row['source'],
                    'kind': event_row['kind'],
                    'subject_ref': event_row['subject_ref'],
                    'occurred_at': event_row['occurred_at'],
                    'attrs': json.loads(event_row['attrs_json']),
                    'raw_ref': event_row['raw_ref'],
                    'trace_id': event_row['trace_id'],
                    'cancel_propagation': bool(event_row['cancel_propagation']),
                    'received_at': event_row['received_at'],
                    'rule_set_fingerprint': event_row['rule_set_fingerprint'],
                    'policy_evaluator_version': event_row['policy_evaluator_version'],
                },
                'policy_outcome': {
                    'rule_id': outcome_row['rule_id'],
                    'outcome': outcome_row['outcome'],
                    'details': json.loads(outcome_row['details_json']),
                    'decision_input': (
                        json.loads(outcome_row['decision_input_json'])
                        if outcome_row['decision_input_json'] is not None
                        else None
                    ),
                },
                'action': {
                    'ref': action_row['ref'],
                    'kind': action_row['kind'],
                    'subject_ref': action_row['subject_ref'],
                    'args': json.loads(action_row['args_json']),
                    'status': action_row['status'],
                    'result': (
                        json.loads(action_row['result_json'])
                        if action_row['result_json'] is not None
                        else None
                    ),
                    'error': action_row['error'],
                    'event_ref': event_ref,
                    'rule_id': rule_id,
                    'action_chain_ref': action_row['action_chain_ref'],
                    'rule_action_index': action_row['rule_action_index'],
                    'execution_provenance': json.loads(provenance_json),
                },
            }
            canonical = json.dumps(
                payload,
                sort_keys=True,
                separators=(',', ':'),
                ensure_ascii=False,
            ).encode('utf-8')
        except (json.JSONDecodeError, TypeError, ValueError):
            return None
        digest = hashlib.sha256(canonical).hexdigest()
        return f'{ACTION_EVIDENCE_FINGERPRINT_VERSION}:sha256:{digest}'

    def list_actions(
        self,
        kind: str | None = None,
        *,
        event_ref: str | None = None,
        rule_id: str | None = None,
        limit: int | None = None,
        tolerate_corrupt_evidence: bool = False,
    ) -> list[dict[str, Any]]:
        sql = 'SELECT * FROM actions'
        clauses: list[str] = []
        params: list[Any] = []
        if kind is not None:
            clauses.append('kind = ?')
            params.append(kind)
        if event_ref is not None:
            clauses.append('event_ref = ?')
            params.append(event_ref)
        if rule_id is not None:
            clauses.append('rule_id = ?')
            params.append(rule_id)
        if clauses:
            sql += ' WHERE ' + ' AND '.join(clauses)
        if rule_id is not None:
            sql += (
                ' ORDER BY (rule_action_index IS NULL) ASC, '
                'rule_action_index ASC, id ASC'
            )
        else:
            sql += ' ORDER BY id ASC'
        if limit is not None:
            if not 1 <= limit <= 500:
                raise ValueError('action limit must be between 1 and 500')
            sql += ' LIMIT ?'
            params.append(limit)
        rows = self.query_all(sql, tuple(params))
        decode_json = self._decode_json_evidence if tolerate_corrupt_evidence else json.loads
        return [
            {
                'ref': row['ref'],
                'kind': row['kind'],
                'subject_ref': row['subject_ref'],
                'event_ref': row['event_ref'],
                'rule_id': row['rule_id'],
                'action_chain_ref': row['action_chain_ref'],
                'rule_action_index': row['rule_action_index'],
                'execution_provenance': (
                    decode_json(row['execution_provenance_json'])
                    if row['execution_provenance_json'] is not None
                    else None
                ),
                'status': row['status'],
                'args': decode_json(row['args_json']),
                'result': (
                    decode_json(row['result_json'])
                    if row['result_json']
                    else None
                ),
                'error': row['error'],
            }
            for row in rows
        ]

    @staticmethod
    def _decode_json_evidence(raw: str) -> Any:
        """Decode persisted JSON without turning corrupted audit evidence into a 500."""
        try:
            return json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return {'__invalid_json__': True}

    @staticmethod
    def _rule_rate_limit_window(
        *,
        window_seconds: int,
        now_iso: str,
    ) -> tuple[datetime, str, str]:
        now = datetime.fromisoformat(now_iso)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        now = now.astimezone(timezone.utc)
        bucket_epoch = int(now.timestamp()) // window_seconds * window_seconds
        window_start = datetime.fromtimestamp(bucket_epoch, tz=timezone.utc).isoformat()
        return now, window_start, now.isoformat()

    def inspect_rule_rate_limit(
        self,
        *,
        rule_id: str,
        key_value: str,
        max_count: int,
        window_seconds: int,
        now_iso: str,
    ) -> RateLimitDecision:
        snapshot = self.rule_rate_limit_snapshot()
        return self.inspect_rule_rate_limit_snapshot(
            snapshot,
            rule_id=rule_id,
            key_value=key_value,
            max_count=max_count,
            window_seconds=window_seconds,
            now_iso=now_iso,
        )

    @classmethod
    def inspect_rule_rate_limit_snapshot(
        cls,
        snapshot: RateLimitSnapshot,
        *,
        rule_id: str,
        key_value: str,
        max_count: int,
        window_seconds: int,
        now_iso: str,
    ) -> RateLimitDecision:
        _, window_start, _ = cls._rule_rate_limit_window(
            window_seconds=window_seconds,
            now_iso=now_iso,
        )
        stored = snapshot.get((rule_id, key_value))
        if stored is None or stored[0] != window_start:
            count_before = 0
            count = 1
            allowed = True
        else:
            current_count = stored[1]
            count_before = current_count
            allowed = current_count < max_count
            count = current_count + 1 if allowed else current_count
        return RateLimitDecision(
            allowed=allowed,
            count_before=count_before,
            count=count,
            limit=max_count,
            window_start=window_start,
            window_seconds=window_seconds,
        )

    def rule_rate_limit_snapshot(self) -> RateLimitSnapshot:
        rows = self.query_all(
            '''
            SELECT rule_id, key_value, window_start, count
            FROM rule_rate_limits
            ORDER BY rule_id ASC, key_value ASC
            '''
        )
        return {
            (str(row['rule_id']), str(row['key_value'])): (
                str(row['window_start']),
                int(row['count']),
            )
            for row in rows
        }

    def policy_simulation_snapshot(
        self,
        event_ref: str,
    ) -> tuple[dict[str, Any] | None, RateLimitSnapshot, list[dict[str, Any]]]:
        """Read the event, recorded outcomes, and current limiter state atomically."""
        with self.connect() as conn:
            conn.execute('BEGIN')
            event_row = conn.execute(
                'SELECT * FROM events WHERE ref = ?',
                (event_ref,),
            ).fetchone()
            outcome_rows = conn.execute(
                'SELECT * FROM rule_policy_outcomes WHERE event_ref = ? ORDER BY id ASC',
                (event_ref,),
            ).fetchall()
            rate_rows = conn.execute(
                '''
                SELECT rule_id, key_value, window_start, count
                FROM rule_rate_limits
                ORDER BY rule_id ASC, key_value ASC
                '''
            ).fetchall()
        event = None if event_row is None else self._event_row(event_row)
        snapshot = {
            (str(row['rule_id']), str(row['key_value'])): (
                str(row['window_start']),
                int(row['count']),
            )
            for row in rate_rows
        }
        outcomes = [self._rule_policy_outcome_row(row) for row in outcome_rows]
        return event, snapshot, outcomes

    def policy_replay_snapshot(
        self,
        event_ref: str,
    ) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        """Read a persisted event and its recorded decisions from one SQLite snapshot."""
        with self.connect() as conn:
            conn.execute('BEGIN')
            event_row = conn.execute(
                'SELECT * FROM events WHERE ref = ?',
                (event_ref,),
            ).fetchone()
            outcome_rows = conn.execute(
                'SELECT * FROM rule_policy_outcomes WHERE event_ref = ? ORDER BY id ASC',
                (event_ref,),
            ).fetchall()
        event = None if event_row is None else self._event_row(event_row)
        return event, [self._rule_policy_outcome_row(row) for row in outcome_rows]

    def try_acquire_rule_rate_limit(
        self,
        *,
        rule_id: str,
        key_value: str,
        max_count: int,
        window_seconds: int,
        now_iso: str | None = None,
    ) -> RateLimitDecision:
        current_iso = now_iso or self.now()
        _, window_start, canonical_now = self._rule_rate_limit_window(
            window_seconds=window_seconds,
            now_iso=current_iso,
        )
        with self.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            row = conn.execute(
                '''
                SELECT window_start, count
                FROM rule_rate_limits
                WHERE rule_id = ? AND key_value = ?
                ''',
                (rule_id, key_value),
            ).fetchone()
            if row is not None and str(row['window_start']) == window_start:
                count = int(row['count'])
                count_before = count
                if count >= max_count:
                    return RateLimitDecision(
                        allowed=False,
                        count_before=count_before,
                        count=count,
                        limit=max_count,
                        window_start=window_start,
                        window_seconds=window_seconds,
                    )
                count += 1
                conn.execute(
                    '''
                    UPDATE rule_rate_limits
                    SET count = ?, updated_at = ?
                    WHERE rule_id = ? AND key_value = ?
                    ''',
                    (count, canonical_now, rule_id, key_value),
                )
            else:
                count_before = 0
                count = 1
                conn.execute(
                    '''
                    INSERT INTO rule_rate_limits (
                      rule_id, key_value, window_start, count, updated_at
                    ) VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(rule_id, key_value) DO UPDATE SET
                      window_start=excluded.window_start,
                      count=excluded.count,
                      updated_at=excluded.updated_at
                    ''',
                    (rule_id, key_value, window_start, count, canonical_now),
                )
        return RateLimitDecision(
            allowed=True,
            count_before=count_before,
            count=count,
            limit=max_count,
            window_start=window_start,
            window_seconds=window_seconds,
        )

    def list_rule_rate_limits(self) -> list[dict[str, Any]]:
        rows = self.query_all(
            'SELECT * FROM rule_rate_limits ORDER BY rule_id ASC, key_value ASC'
        )
        return [
            {
                'rule_id': row['rule_id'],
                'key_value': row['key_value'],
                'window_start': row['window_start'],
                'count': int(row['count']),
                'updated_at': row['updated_at'],
            }
            for row in rows
        ]

    def record_rule_policy_outcome(
        self,
        *,
        event_ref: str,
        rule_id: str,
        outcome: str,
        details: dict[str, Any],
        decision_input: dict[str, Any] | None = None,
    ) -> None:
        self.execute(
            '''
            INSERT INTO rule_policy_outcomes (
              event_ref, rule_id, outcome, details_json, decision_input_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            ''',
            (
                event_ref,
                rule_id,
                outcome,
                json.dumps(details),
                json.dumps(decision_input) if decision_input is not None else None,
                self.now(),
            ),
        )

    def list_rule_policy_outcomes(
        self,
        event_ref: str | None = None,
        *,
        rule_id: str | None = None,
        outcome: str | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        sql = 'SELECT * FROM rule_policy_outcomes'
        clauses: list[str] = []
        params: list[Any] = []
        if event_ref is not None:
            clauses.append('event_ref = ?')
            params.append(event_ref)
        if rule_id is not None:
            clauses.append('rule_id = ?')
            params.append(rule_id)
        if outcome is not None:
            clauses.append('outcome = ?')
            params.append(outcome)
        if clauses:
            sql += ' WHERE ' + ' AND '.join(clauses)
        sql += ' ORDER BY id ASC'
        if limit is not None:
            if not 1 <= limit <= 500:
                raise ValueError('policy outcome limit must be between 1 and 500')
            sql += ' LIMIT ?'
            params.append(limit)
        rows = self.query_all(sql, tuple(params))
        return [self._rule_policy_outcome_row(row) for row in rows]

    @staticmethod
    def _rule_policy_outcome_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            'event_ref': row['event_ref'],
            'rule_id': row['rule_id'],
            'outcome': row['outcome'],
            'details': json.loads(row['details_json']),
            'decision_input': (
                json.loads(row['decision_input_json'])
                if row['decision_input_json'] is not None
                else None
            ),
            'created_at': row['created_at'],
        }

    def upsert_schedule(self, name: str, poller: str, interval_seconds: int, enabled: bool, config: dict[str, Any]) -> None:
        now = self.now()
        self.execute(
            '''
            INSERT INTO schedules (name, poller, interval_seconds, enabled, config_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(name) DO UPDATE SET
              poller=excluded.poller,
              interval_seconds=excluded.interval_seconds,
              enabled=excluded.enabled,
              config_json=excluded.config_json,
              updated_at=excluded.updated_at
            ''',
            (name, poller, interval_seconds, 1 if enabled else 0, json.dumps(config), now, now),
        )

    def sync_schedules(self, schedules: list[dict[str, Any]]) -> None:
        """Atomically upsert configured schedules and disable stale rows."""
        now = self.now()
        configured_names: list[str] = []
        with self.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            for schedule in schedules:
                name = str(schedule['name'])
                configured_names.append(name)
                conn.execute(
                    '''
                    INSERT INTO schedules (
                      name, poller, interval_seconds, enabled,
                      config_json, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(name) DO UPDATE SET
                      poller=excluded.poller,
                      interval_seconds=excluded.interval_seconds,
                      enabled=excluded.enabled,
                      config_json=excluded.config_json,
                      updated_at=excluded.updated_at
                    ''',
                    (
                        name,
                        str(schedule['poller']),
                        int(schedule['interval_seconds']),
                        1 if bool(schedule['enabled']) else 0,
                        json.dumps(schedule['config']),
                        now,
                        now,
                    ),
                )
            if configured_names:
                placeholders = ', '.join('?' for _ in configured_names)
                conn.execute(
                    f'UPDATE schedules SET enabled = 0, updated_at = ? '
                    f'WHERE name NOT IN ({placeholders})',
                    (now, *configured_names),
                )
            else:
                conn.execute('UPDATE schedules SET enabled = 0, updated_at = ?', (now,))

    def list_schedules(self) -> list[dict[str, Any]]:
        rows = self.query_all('SELECT * FROM schedules ORDER BY name ASC')
        return [
            {
                'name': row['name'],
                'poller': row['poller'],
                'interval_seconds': row['interval_seconds'],
                'enabled': bool(row['enabled']),
                'config': json.loads(row['config_json']),
                'last_run_at': row['last_run_at'],
            }
            for row in rows
        ]

    def due_schedules(self, now_iso: str) -> list[dict[str, Any]]:
        now = datetime.fromisoformat(now_iso)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        rows = self.query_all('SELECT * FROM schedules WHERE enabled = 1 ORDER BY name ASC')
        due: list[dict[str, Any]] = []
        for row in rows:
            last_run_at = row['last_run_at']
            if last_run_at is not None:
                last_run = datetime.fromisoformat(last_run_at)
                if last_run.tzinfo is None:
                    last_run = last_run.replace(tzinfo=timezone.utc)
                elapsed = (now - last_run).total_seconds()
                if elapsed < int(row['interval_seconds']):
                    continue
            due.append(
                {
                    'name': row['name'],
                    'poller': row['poller'],
                    'interval_seconds': row['interval_seconds'],
                    'enabled': bool(row['enabled']),
                    'config': json.loads(row['config_json']),
                }
            )
        return due

    def try_claim_schedule(
        self,
        name: str,
        *,
        now_iso: str,
        lease_seconds: float,
    ) -> str | None:
        """Atomically claim one due schedule across threads and daemon processes."""
        now = datetime.fromisoformat(now_iso)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        lease_expires_at = (now + timedelta(seconds=max(1.0, lease_seconds))).isoformat()
        owner_token = uuid4().hex
        with self.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            schedule = conn.execute(
                'SELECT enabled, interval_seconds, last_run_at FROM schedules WHERE name = ?',
                (name,),
            ).fetchone()
            if schedule is None or not bool(schedule['enabled']):
                return None
            last_run_at = schedule['last_run_at']
            if last_run_at is not None:
                last_run = datetime.fromisoformat(str(last_run_at))
                if last_run.tzinfo is None:
                    last_run = last_run.replace(tzinfo=timezone.utc)
                if (now - last_run).total_seconds() < int(schedule['interval_seconds']):
                    return None
            claim = conn.execute(
                'SELECT lease_expires_at FROM schedule_claims WHERE schedule_name = ?',
                (name,),
            ).fetchone()
            if claim is not None:
                claim_until = datetime.fromisoformat(str(claim['lease_expires_at']))
                if claim_until.tzinfo is None:
                    claim_until = claim_until.replace(tzinfo=timezone.utc)
                if claim_until > now:
                    return None
            conn.execute(
                '''
                INSERT INTO schedule_claims (schedule_name, owner_token, lease_expires_at, claimed_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(schedule_name) DO UPDATE SET
                  owner_token=excluded.owner_token,
                  lease_expires_at=excluded.lease_expires_at,
                  claimed_at=excluded.claimed_at
                ''',
                (name, owner_token, lease_expires_at, now.isoformat()),
            )
        return owner_token

    def finish_schedule_run(
        self,
        name: str,
        owner_token: str,
        *,
        ran_at: str | None = None,
    ) -> bool:
        """Finish a schedule only if the caller still owns its execution lease."""
        completed_at = ran_at or self.now()
        with self.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            claim = conn.execute(
                '''
                SELECT owner_token, lease_expires_at
                FROM schedule_claims
                WHERE schedule_name = ?
                ''',
                (name,),
            ).fetchone()
            if claim is None or str(claim['owner_token']) != owner_token:
                return False
            lease_until = datetime.fromisoformat(str(claim['lease_expires_at']))
            completed = datetime.fromisoformat(completed_at)
            if lease_until.tzinfo is None:
                lease_until = lease_until.replace(tzinfo=timezone.utc)
            if completed.tzinfo is None:
                completed = completed.replace(tzinfo=timezone.utc)
            if lease_until <= completed:
                return False
            conn.execute(
                'UPDATE schedules SET last_run_at = ?, updated_at = ? WHERE name = ?',
                (completed_at, completed_at, name),
            )
            conn.execute(
                'DELETE FROM schedule_claims WHERE schedule_name = ? AND owner_token = ?',
                (name, owner_token),
            )
        return True

    def renew_schedule_claim(
        self,
        name: str,
        owner_token: str,
        *,
        lease_seconds: float,
        now_iso: str | None = None,
    ) -> bool:
        """Extend a live schedule lease only while the caller still owns it."""
        now = datetime.fromisoformat(now_iso) if now_iso is not None else datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        lease_expires_at = (now + timedelta(seconds=max(1.0, lease_seconds))).isoformat()
        with self.connect() as conn:
            cursor = conn.execute(
                '''
                UPDATE schedule_claims
                SET lease_expires_at = ?
                WHERE schedule_name = ? AND owner_token = ? AND lease_expires_at > ?
                ''',
                (lease_expires_at, name, owner_token, now.isoformat()),
            )
        return cursor.rowcount == 1

    def get_plugin_state(self, namespace: str, state_key: str, default: Any = None) -> Any:
        row = self.query_one(
            'SELECT value_json FROM plugin_state WHERE namespace = ? AND state_key = ?',
            (namespace, state_key),
        )
        if row is None:
            return default
        return json.loads(row['value_json'])

    def set_plugin_state(self, namespace: str, state_key: str, value: Any) -> None:
        now = self.now()
        self.execute(
            '''
            INSERT INTO plugin_state (namespace, state_key, value_json, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(namespace, state_key) DO UPDATE SET
              value_json=excluded.value_json,
              updated_at=excluded.updated_at
            ''',
            (namespace, state_key, json.dumps(value), now),
        )

    def prune_history(
        self,
        *,
        now_iso: str,
        event_retention_days: int | None,
        action_retention_days: int | None,
    ) -> dict[str, int]:
        now = datetime.fromisoformat(now_iso)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        events_deleted = 0
        actions_deleted = 0
        with self.connect() as conn:
            if event_retention_days is not None:
                cutoff = (now - timedelta(days=event_retention_days)).isoformat()
                events_deleted = conn.execute('DELETE FROM events WHERE received_at < ?', (cutoff,)).rowcount
            if action_retention_days is not None:
                cutoff = (now - timedelta(days=action_retention_days)).isoformat()
                actions_deleted = conn.execute('DELETE FROM actions WHERE created_at < ?', (cutoff,)).rowcount
        return {'events_deleted': int(events_deleted), 'actions_deleted': int(actions_deleted)}

    _ALLOWED_TABLES = frozenset(
        {
            'events',
            'actions',
            'rule_rate_limits',
            'rule_policy_outcomes',
            'schedules',
            'schedule_claims',
            'plugin_state',
        }
    )

    def table_count(self, table: str) -> int:
        if table not in self._ALLOWED_TABLES:
            raise ValueError(f'unknown table: {table!r}')
        row = self.query_one(f'SELECT COUNT(*) AS count FROM {table}')
        if row is None:
            return 0
        return int(row['count'])
