#!/usr/bin/env python3
"""Generate deterministic Rust Baxter conformance fixtures from the Python oracle.

The existing packages/call-baxter runtime is the behavioral authority.  This tool only invokes
pure model/rule/template logic, fixed-time policy inspection, pure in-process test executors, and
temporary SQLite databases.  It never loads production plugins or performs network/service I/O.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
import tempfile
from typing import Any

# Do not create Python bytecode anywhere in the authoritative Python source tree.
sys.dont_write_bytecode = True

REPO_ROOT = Path(__file__).resolve().parents[3]
PYTHON_SRC = REPO_ROOT / "packages" / "call-baxter" / "src"
if str(PYTHON_SRC) not in sys.path:
    sys.path.insert(0, str(PYTHON_SRC))

from pydantic import ValidationError  # noqa: E402

from call_baxter.context import ContextSpec  # noqa: E402
from call_baxter.models import (  # noqa: E402
    ActionDefinition,
    ActionExecutionContract,
    ActionInvocation,
    ActionResult,
    EventDefinition,
    EventEnvelope,
    MatchSpec,
    RateLimitSpec,
    RuleSpec,
)
from call_baxter.registry import Registry  # noqa: E402
from call_baxter.rules import ordered_rule_specs, rule_set_fingerprint  # noqa: E402
from call_baxter.runtime_actions import ActionRunner  # noqa: E402
from call_baxter.runtime_rules import POLICY_EVALUATOR_VERSION, RuleEngine  # noqa: E402
from call_baxter.store.db import (  # noqa: E402
    ACTION_EVIDENCE_FINGERPRINT_VERSION,
    Database,
    RateLimitSnapshot,
)
from call_baxter.template import render_rule_variables  # noqa: E402


CORPUS_VERSION = "rust-baxter-conformance/1"
FIXED_OCCURRED_AT = datetime(2026, 9, 5, 8, 0, 0, tzinfo=timezone.utc)
FIXED_RECEIVED_AT = "2026-09-05T08:00:05+00:00"
FIXED_WINDOW_START = "2026-09-05T08:00:00+00:00"
FIXTURE_DIR = Path(__file__).with_name("fixtures")

ORACLE_SOURCE_FILES = (
    "packages/call-baxter/src/call_baxter/models.py",
    "packages/call-baxter/src/call_baxter/rules.py",
    "packages/call-baxter/src/call_baxter/runtime_rules.py",
    "packages/call-baxter/src/call_baxter/template.py",
    "packages/call-baxter/src/call_baxter/runtime_actions.py",
    "packages/call-baxter/src/call_baxter/store/db.py",
)


class FixedDatabase(Database):
    """Temporary oracle database with a deterministic clock."""

    def now(self) -> str:
        return FIXED_RECEIVED_AT


def _event(
    *,
    kind: str = "demo.event.created",
    source: str = "fixture-source",
    attrs: dict[str, Any] | None = None,
    cancel_propagation: bool = False,
) -> EventEnvelope:
    return EventEnvelope(
        source=source,
        kind=kind,
        subject_ref="subject-42",
        occurred_at=FIXED_OCCURRED_AT,
        attrs=attrs if attrs is not None else {"actor": {"id": "alice"}, "role": "admin"},
        raw_ref="raw-1",
        trace_id="trace-1",
        cancel_propagation=cancel_propagation,
    )


def _rule(
    rule_id: str,
    *,
    priority: int = 0,
    kind: str = "demo.*",
    source: str | None = None,
    attrs: dict[str, Any] | None = None,
    conflict_group: str | None = None,
    rate_limit: RateLimitSpec | None = None,
    actions: list[ActionInvocation] | None = None,
    variables: dict[str, Any] | None = None,
    enabled: bool = True,
) -> RuleSpec:
    return RuleSpec(
        id=rule_id,
        enabled=enabled,
        priority=priority,
        match=MatchSpec(source=source, kind=kind, attrs=attrs or {}),
        conflict_group=conflict_group,
        rate_limit=rate_limit,
        actions=actions or [],
        variables=variables or {},
    )


def _engine() -> RuleEngine:
    # Inspection paths do not touch the database.  A harmless path is still supplied because the
    # Python type owns a Database instance.
    db = FixedDatabase(Path(tempfile.gettempdir()) / "rust-baxter-conformance-unused.sqlite3")
    return RuleEngine(db=db, actions=ActionRunner(db=db, runtime_context=None))


def _normalized_shapes_fixture() -> dict[str, Any]:
    event = _event(
        attrs={
            "actor": {"id": 7, "name": "Ada"},
            "tags": ["one", "two"],
            "active": True,
        }
    )
    rule = RuleSpec(
        id="shape-rule",
        enabled=True,
        priority=17,
        match=MatchSpec(
            source="fixture-source",
            kind="demo.event.*",
            attrs={"active": True},
        ),
        actions=[
            ActionInvocation(
                kind="fixture.echo",
                subject_ref=None,
                args={"text": "{{ vars.label }}", "actor": "{{ event.attrs.actor.id }}"},
                on_success=[
                    ActionInvocation(kind="fixture.audit", args={"code": "{{ result.code }}"})
                ],
            )
        ],
        execution_mode="sequential",
        stop_on_error=True,
        conflict_group="shape.group",
        rate_limit=RateLimitSpec(key_attr="actor.id", max_count=3, window_seconds=60),
        variables={"label": "actor-{{ event.attrs.actor.name }}"},
    )
    return {
        "corpus_version": CORPUS_VERSION,
        "event_envelope_model_dump_json": event.model_dump(mode="json"),
        "rule_spec_model_dump_json": rule.model_dump(mode="json"),
    }


def _matching_fixture() -> dict[str, Any]:
    engine = _engine()
    kind_cases = [
        ("star_matches_dotted_suffix", "demo.*", "demo.event.created"),
        ("question_mark", "demo.event.?reated", "demo.event.created"),
        ("bracket_class", "demo.event.[cr]reated", "demo.event.created"),
        ("negated_bracket_class", "demo.event.[!x]reated", "demo.event.created"),
        ("range_class", "demo.event.v[0-9]", "demo.event.v7"),
        ("star_crosses_additional_dots", "demo.*", "demo.event.created.extra"),
        ("case_sensitive_on_oracle_platform", "Demo.*", "demo.event.created"),
        ("non_match", "demo.message.*", "demo.event.created"),
    ]
    kind_results = []
    for name, pattern, event_kind in kind_cases:
        rule = _rule(name, kind=pattern)
        event = _event(kind=event_kind)
        kind_results.append(
            {
                "name": name,
                "pattern": pattern,
                "event_kind": event_kind,
                "matches": engine.matches(rule, event),
            }
        )

    match_cases = [
        (
            "source_exact_match",
            _rule("r", source="fixture-source"),
            _event(source="fixture-source"),
        ),
        (
            "source_case_mismatch",
            _rule("r", source="fixture-source"),
            _event(source="Fixture-Source"),
        ),
        (
            "top_level_attr_match_allows_extra_event_attrs",
            _rule("r", attrs={"role": "admin"}),
            _event(attrs={"role": "admin", "extra": 1}),
        ),
        (
            "nested_dict_is_exact_not_recursive_subset",
            _rule("r", attrs={"meta": {"role": "admin"}}),
            _event(attrs={"meta": {"role": "admin", "extra": 1}}),
        ),
        (
            "dotted_match_attr_is_literal_top_level_key",
            _rule("r", attrs={"meta.role": "admin"}),
            _event(attrs={"meta": {"role": "admin"}}),
        ),
        (
            "disabled_rule_never_matches",
            _rule("r", enabled=False),
            _event(),
        ),
    ]
    match_results = []
    for name, rule, event in match_cases:
        match_results.append(
            {
                "name": name,
                "rule_match": rule.match.model_dump(mode="json"),
                "event": event.model_dump(mode="json"),
                "matches": engine.matches(rule, event),
            }
        )

    unordered = [
        _rule("zeta", priority=10),
        _rule("alpha", priority=10),
        _rule("middle", priority=20),
        _rule("low", priority=-1),
    ]
    return {
        "corpus_version": CORPUS_VERSION,
        "ordering": {
            "input_ids": [rule.id for rule in unordered],
            "ordered_ids": [rule.id for rule in ordered_rule_specs(unordered)],
            "contract": "descending priority, then lexical rule id",
        },
        "fnmatch_kind_cases": kind_results,
        "source_and_shallow_attrs_cases": match_results,
    }


def _decision_rows(
    event: EventEnvelope,
    rules: list[RuleSpec],
    *,
    snapshot: RateLimitSnapshot | None = None,
) -> list[dict[str, Any]]:
    engine = _engine()
    decisions = engine._evaluate_policy(  # noqa: SLF001 - private Python oracle is intentional.
        event,
        rules,
        rate_limit_mode="inspect",
        now_iso=FIXED_RECEIVED_AT,
        rate_limit_snapshot=snapshot or {},
    )
    rows: list[dict[str, Any]] = []
    for decision in decisions:
        rows.append(
            {
                "rule_id": decision.rule.id,
                "outcome": decision.outcome.model_dump(mode="json"),
                "variables": decision.variables,
                "decision_input": (
                    decision.decision_input.model_dump(mode="json")
                    if decision.decision_input is not None
                    else None
                ),
            }
        )
    return rows


def _snapshot_rows(snapshot: RateLimitSnapshot) -> list[dict[str, Any]]:
    return [
        {
            "rule_id": rule_id,
            "key_value": key_value,
            "window_start": window_start,
            "count": count,
        }
        for (rule_id, key_value), (window_start, count) in sorted(snapshot.items())
    ]


def _policy_fixture() -> dict[str, Any]:
    conflict_rules = [
        _rule("z-low", priority=10, conflict_group="one"),
        _rule("a-high", priority=20, conflict_group="one"),
        _rule("b-independent", priority=15),
    ]
    rate_rule = _rule(
        "rate-rule",
        priority=5,
        rate_limit=RateLimitSpec(key_attr="actor.id", max_count=2, window_seconds=60),
    )
    selected_snapshot: RateLimitSnapshot = {
        ("rate-rule", "str:alice"): (FIXED_WINDOW_START, 1)
    }
    limited_snapshot: RateLimitSnapshot = {
        ("rate-rule", "str:alice"): (FIXED_WINDOW_START, 2)
    }

    canonical_values: list[tuple[str, Any]] = [
        ("positive_int", 7),
        ("zero_int", 0),
        ("negative_int", -3),
        ("string", "alice"),
        ("unicode_string", "grüße"),
        ("bool_invalid", True),
        ("null_invalid", None),
        ("empty_string_invalid", ""),
        ("float_invalid", 1.5),
        ("list_invalid", [1]),
    ]
    engine = _engine()
    canonical_cases = [
        {
            "name": name,
            "input": value,
            "canonical_key": engine.canonical_rate_limit_key(value),
        }
        for name, value in canonical_values
    ]

    scenarios = [
        {
            "name": "conflict_group_winner_and_skip",
            "event": _event().model_dump(mode="json"),
            "snapshot": [],
            "decisions": _decision_rows(_event(), conflict_rules),
        },
        {
            "name": "cancel_propagation_stops_after_first_matching_decision",
            "event": _event(cancel_propagation=True).model_dump(mode="json"),
            "snapshot": [],
            "decisions": _decision_rows(
                _event(cancel_propagation=True), conflict_rules
            ),
        },
        {
            "name": "rate_limit_selected",
            "event": _event(attrs={"actor": {"id": "alice"}}).model_dump(mode="json"),
            "snapshot": _snapshot_rows(selected_snapshot),
            "decisions": _decision_rows(
                _event(attrs={"actor": {"id": "alice"}}),
                [rate_rule],
                snapshot=selected_snapshot,
            ),
        },
        {
            "name": "rate_limited",
            "event": _event(attrs={"actor": {"id": "alice"}}).model_dump(mode="json"),
            "snapshot": _snapshot_rows(limited_snapshot),
            "decisions": _decision_rows(
                _event(attrs={"actor": {"id": "alice"}}),
                [rate_rule],
                snapshot=limited_snapshot,
            ),
        },
        {
            "name": "rate_limit_key_missing",
            "event": _event(attrs={"actor": {}}).model_dump(mode="json"),
            "snapshot": [],
            "decisions": _decision_rows(_event(attrs={"actor": {}}), [rate_rule]),
        },
        {
            "name": "rate_limit_key_invalid_bool",
            "event": _event(attrs={"actor": {"id": True}}).model_dump(mode="json"),
            "snapshot": [],
            "decisions": _decision_rows(
                _event(attrs={"actor": {"id": True}}), [rate_rule]
            ),
        },
        {
            "name": "rate_limit_key_invalid_null",
            "event": _event(attrs={"actor": {"id": None}}).model_dump(mode="json"),
            "snapshot": [],
            "decisions": _decision_rows(
                _event(attrs={"actor": {"id": None}}), [rate_rule]
            ),
        },
    ]
    return {
        "corpus_version": CORPUS_VERSION,
        "fixed_now": FIXED_RECEIVED_AT,
        "fixed_window_start_for_60_seconds": FIXED_WINDOW_START,
        "canonical_rate_limit_keys": canonical_cases,
        "scenarios": scenarios,
    }


def _validation_result(payload: dict[str, Any]) -> dict[str, Any]:
    try:
        rule = RuleSpec.model_validate(payload)
    except ValidationError as exc:
        return {
            "ok": False,
            "errors": [
                {
                    "loc": [str(part) for part in error["loc"]],
                    "type": str(error["type"]),
                    "message": str(error["msg"]),
                }
                for error in exc.errors(include_url=False)
            ],
        }
    return {"ok": True, "rule": rule.model_dump(mode="json")}


def _variables_fixture() -> dict[str, Any]:
    valid = _rule(
        "vars-valid",
        variables={
            "base": "{{ event.attrs.user.name }}",
            "greeting": "hello {{ vars.base }}",
            "structured": {
                "label": "{{ vars.greeting }}",
                "id": "{{ event.attrs.user.id }}",
            },
        },
        actions=[
            ActionInvocation(
                kind="fixture.echo",
                args={"label": "{{ vars.structured.label }}"},
            )
        ],
    )
    variable_event = _event(attrs={"user": {"name": "Ada", "id": 7}})
    rendered = render_rule_variables(valid.variables, variable_event)

    base_payload = {
        "id": "vars-invalid",
        "match": {"kind": "demo.*"},
        "actions": [],
    }
    undefined = {
        **base_payload,
        "variables": {"a": "{{ vars.missing }}"},
    }
    cycle = {
        **base_payload,
        "variables": {"a": "{{ vars.b }}", "b": "{{ vars.a }}"},
    }
    action_undefined = {
        **base_payload,
        "variables": {"known": "value"},
        "actions": [
            {"kind": "fixture.echo", "args": {"value": "{{ vars.unknown }}"}}
        ],
    }
    unresolved_rule = _rule(
        "runtime-unresolved",
        variables={"required": "{{ event.attrs.missing.path }}"},
    )
    try:
        render_rule_variables(unresolved_rule.variables, _event(attrs={}))
    except ValueError as exc:
        runtime_unresolved = {"ok": False, "error": str(exc)}
    else:
        runtime_unresolved = {"ok": True}

    return {
        "corpus_version": CORPUS_VERSION,
        "valid_dependency_render": {
            "rule": valid.model_dump(mode="json"),
            "event": variable_event.model_dump(mode="json"),
            "rendered_variables": rendered,
        },
        "validation_cases": {
            "undefined_variable_reference": _validation_result(undefined),
            "cycle": _validation_result(cycle),
            "action_undefined_variable_reference": _validation_result(action_undefined),
        },
        "runtime_unresolved_event_reference": runtime_unresolved,
    }


def _pure_registry(executed: list[dict[str, Any]]) -> Registry:
    registry = Registry()
    empty = ContextSpec()

    results = {
        "root.success": ActionResult(
            ok=True,
            code="done",
            message="worked",
            outputs={"token": "SUCCESS", "nested": {"value": 7}},
        ),
        "root.error": ActionResult(
            ok=False,
            code="failed",
            message="boom",
            outputs={"token": "ERROR", "nested": {"value": 9}},
        ),
        "follow.success": ActionResult(ok=True, code="followed-success"),
        "follow.error": ActionResult(ok=True, code="followed-error"),
        "never": ActionResult(ok=True, code="unexpected"),
    }

    def executor(action: ActionInvocation, _context: Any) -> ActionResult:
        executed.append(action.model_dump(mode="json"))
        return results[action.kind]

    for kind in results:
        registry.add_action_type(
            ActionDefinition(kind=kind, description="pure conformance executor", expects=empty),
            executor,
        )
    return registry


def _run_followup_case(root_kind: str) -> dict[str, Any]:
    executed: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="rust-baxter-conformance-") as temp_dir:
        db = FixedDatabase(Path(temp_dir) / "oracle.sqlite3")
        db.init_schema()
        runner = ActionRunner(db=db, runtime_context=None)
        registry = _pure_registry(executed)
        event = _event(attrs={"seed": "seed-1"})
        action = ActionInvocation(
            kind=root_kind,
            args={"seed": "{{ event.attrs.seed }}", "label": "{{ vars.label }}"},
            on_success=[
                ActionInvocation(
                    kind="follow.success",
                    subject_ref="literal-{{ result.outputs.token }}",
                    args={
                        "branch": "success",
                        "code": "{{ result.code }}",
                        "message": "parent={{ result.message }}",
                        "token": "{{ result.outputs.token }}",
                        "nested": "{{ result.outputs.nested.value }}",
                        "missing_exact": "{{ result.outputs.missing }}",
                        "event_seed": "{{ event.attrs.seed }}",
                        "variable": "{{ vars.label }}",
                    },
                )
            ],
            on_error=[
                ActionInvocation(
                    kind="follow.error",
                    args={
                        "branch": "error",
                        "code": "{{ result.code }}",
                        "message": "parent={{ result.message }}",
                        "token": "{{ result.outputs.token }}",
                        "variable": "{{ vars.label }}",
                    },
                )
            ],
        )
        refs, ok = runner.run_chain(
            action,
            event,
            registry,
            variables={"label": "fixture-label"},
        )
        rows = db.list_actions()
    return {
        "root_kind": root_kind,
        "refs": refs,
        "chain_ok": ok,
        "executed_invocations": executed,
        "stored_actions": rows,
    }


def _action_followups_fixture() -> dict[str, Any]:
    return {
        "corpus_version": CORPUS_VERSION,
        "notes": [
            "Executors are pure in-process fixture functions; no production plugin is loaded.",
            "Only args are template-rendered by ActionRunner; subject_ref remains literal.",
            "An exact unresolved result.outputs reference becomes null when a parent result exists.",
        ],
        "success_parent": _run_followup_case("root.success"),
        "error_parent": _run_followup_case("root.error"),
    }


def _evidence_payload_from_rows(conn: Any, action_row: Any) -> dict[str, Any]:
    """Mirror the documented helper input solely to expose the canonical input example.

    The result is checked against Database._action_evidence_fingerprint below, so a drift in this
    extraction fails generation instead of silently emitting a self-consistent reimplementation.
    """
    event_ref = action_row["event_ref"]
    rule_id = action_row["rule_id"]
    event_row = conn.execute("SELECT * FROM events WHERE ref = ?", (event_ref,)).fetchone()
    outcome_rows = conn.execute(
        """
        SELECT * FROM rule_policy_outcomes
        WHERE event_ref = ? AND rule_id = ? AND outcome = 'selected'
        ORDER BY id ASC
        """,
        (event_ref, rule_id),
    ).fetchall()
    if event_row is None or len(outcome_rows) != 1:
        raise RuntimeError("fixture did not produce exactly one selected authorizing outcome")
    outcome_row = outcome_rows[0]
    return {
        "version": ACTION_EVIDENCE_FINGERPRINT_VERSION,
        "event": {
            "ref": event_row["ref"],
            "source": event_row["source"],
            "kind": event_row["kind"],
            "subject_ref": event_row["subject_ref"],
            "occurred_at": event_row["occurred_at"],
            "attrs": json.loads(event_row["attrs_json"]),
            "raw_ref": event_row["raw_ref"],
            "trace_id": event_row["trace_id"],
            "cancel_propagation": bool(event_row["cancel_propagation"]),
            "received_at": event_row["received_at"],
            "rule_set_fingerprint": event_row["rule_set_fingerprint"],
            "policy_evaluator_version": event_row["policy_evaluator_version"],
        },
        "policy_outcome": {
            "rule_id": outcome_row["rule_id"],
            "outcome": outcome_row["outcome"],
            "details": json.loads(outcome_row["details_json"]),
            "decision_input": (
                json.loads(outcome_row["decision_input_json"])
                if outcome_row["decision_input_json"] is not None
                else None
            ),
        },
        "action": {
            "ref": action_row["ref"],
            "kind": action_row["kind"],
            "subject_ref": action_row["subject_ref"],
            "args": json.loads(action_row["args_json"]),
            "status": action_row["status"],
            "result": (
                json.loads(action_row["result_json"])
                if action_row["result_json"] is not None
                else None
            ),
            "error": action_row["error"],
            "event_ref": event_ref,
            "rule_id": rule_id,
            "action_chain_ref": action_row["action_chain_ref"],
            "rule_action_index": action_row["rule_action_index"],
            "execution_provenance": json.loads(action_row["execution_provenance_json"]),
        },
    }


def _fingerprints_fixture() -> dict[str, Any]:
    fingerprint_rules = [
        _rule("z-last", priority=1),
        _rule("a-first", priority=3),
        _rule("b-middle", priority=1),
    ]

    with tempfile.TemporaryDirectory(prefix="rust-baxter-conformance-") as temp_dir:
        db = FixedDatabase(Path(temp_dir) / "oracle.sqlite3")
        db.init_schema()
        registry = Registry()
        empty = ContextSpec()
        registry.add_event_type(
            EventDefinition(kind="evidence.event", description="fixture event", yields=empty)
        )

        def pure_executor(action: ActionInvocation, _context: Any) -> ActionResult:
            return ActionResult(
                ok=True,
                code="evidence-ok",
                message="grüße",
                outputs={"echo": action.args, "unicode": "✓"},
            )

        registry.add_action_type(
            ActionDefinition(
                kind="evidence.echo",
                description="pure evidence fixture",
                expects=empty,
            ),
            pure_executor,
            execution_contract=ActionExecutionContract(
                replay_safety="pure_read_only",
                side_effect_scope="none",
                authorization_scope="selected_rule_policy",
                idempotency="not_required",
                retry_safety="safe",
            ),
        )
        evidence_rule = _rule(
            "evidence-rule",
            priority=11,
            kind="evidence.*",
            actions=[
                ActionInvocation(
                    kind="evidence.echo",
                    args={"z": 2, "a": "grüße", "nested": {"b": 2, "a": 1}},
                )
            ],
        )
        event = _event(
            kind="evidence.event",
            attrs={"message": "Grüße", "count": 2, "nested": {"b": 2, "a": 1}},
        )
        runner = ActionRunner(db=db, runtime_context=None)
        engine = RuleEngine(db=db, actions=runner)
        published = engine.publish_event(event, registry, [evidence_rule])
        if len(published.action_refs) != 1:
            raise RuntimeError("evidence fixture expected exactly one action")
        action_ref = published.action_refs[0]
        with db.connect() as conn:
            conn.execute("BEGIN")
            action_row = conn.execute(
                "SELECT * FROM actions WHERE ref = ?", (action_ref,)
            ).fetchone()
            if action_row is None:
                raise RuntimeError("evidence fixture action row missing")
            helper_output = db._action_evidence_fingerprint(  # noqa: SLF001
                conn, action_row
            )
            payload = _evidence_payload_from_rows(conn, action_row)
            stored_output = action_row["action_evidence_fingerprint"]
        canonical = json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )
        recomputed = (
            f"{ACTION_EVIDENCE_FINGERPRINT_VERSION}:sha256:"
            f"{hashlib.sha256(canonical.encode('utf-8')).hexdigest()}"
        )
        if helper_output != recomputed or stored_output != helper_output:
            raise RuntimeError(
                "canonical evidence example diverged from Python _action_evidence_fingerprint"
            )
        fingerprint_status = db.action_evidence_fingerprint_status(action_ref)

    return {
        "corpus_version": CORPUS_VERSION,
        "metadata": {
            "policy_evaluator_version": POLICY_EVALUATOR_VERSION,
            "action_evidence_fingerprint_version": ACTION_EVIDENCE_FINGERPRINT_VERSION,
            "database_schema_version": Database.CURRENT_SCHEMA_VERSION,
        },
        "rule_set_fingerprint": {
            "input_rule_ids": [rule.id for rule in fingerprint_rules],
            "ordered_rule_ids": [rule.id for rule in ordered_rule_specs(fingerprint_rules)],
            "normalized_rules": [
                rule.model_dump(mode="json") for rule in ordered_rule_specs(fingerprint_rules)
            ],
            "output": rule_set_fingerprint(fingerprint_rules),
        },
        "action_evidence_fingerprint": {
            "canonical_input": payload,
            "canonical_json_utf8_text": canonical,
            "helper_output": helper_output,
            "stored_output": stored_output,
            "status": fingerprint_status,
        },
    }


def build_fixture_objects() -> dict[str, dict[str, Any]]:
    return {
        "normalized_shapes.json": _normalized_shapes_fixture(),
        "ordering_and_matching.json": _matching_fixture(),
        "policy_evaluation.json": _policy_fixture(),
        "variables.json": _variables_fixture(),
        "action_followups.json": _action_followups_fixture(),
        "fingerprints.json": _fingerprints_fixture(),
    }


def _json_text(value: Any) -> str:
    return json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def render_fixture_files() -> dict[str, str]:
    objects = build_fixture_objects()
    rendered = {name: _json_text(value) for name, value in sorted(objects.items())}
    source_hashes = {
        relative: hashlib.sha256((REPO_ROOT / relative).read_bytes()).hexdigest()
        for relative in ORACLE_SOURCE_FILES
    }
    fixture_hashes = {
        name: hashlib.sha256(content.encode("utf-8")).hexdigest()
        for name, content in sorted(rendered.items())
    }
    manifest = {
        "corpus_version": CORPUS_VERSION,
        "authority": "packages/call-baxter Python runtime",
        "deterministic_clock": {
            "occurred_at": FIXED_OCCURRED_AT.isoformat(),
            "received_at": FIXED_RECEIVED_AT,
        },
        "metadata": {
            "policy_evaluator_version": POLICY_EVALUATOR_VERSION,
            "action_evidence_fingerprint_version": ACTION_EVIDENCE_FINGERPRINT_VERSION,
            "database_schema_version": Database.CURRENT_SCHEMA_VERSION,
        },
        "oracle_source_sha256": source_hashes,
        "fixture_sha256": fixture_hashes,
        "side_effect_contract": {
            "production_plugins_loaded": False,
            "external_network_or_http": False,
            "telegram_mastodon_bluesky_x": False,
            "temporary_sqlite_only": True,
        },
    }
    rendered["manifest.json"] = _json_text(manifest)
    return dict(sorted(rendered.items()))


def check_fixtures() -> list[str]:
    expected = render_fixture_files()
    problems: list[str] = []
    actual_names = sorted(path.name for path in FIXTURE_DIR.glob("*.json")) if FIXTURE_DIR.exists() else []
    if actual_names != sorted(expected):
        problems.append(
            "fixture file set differs: "
            f"expected={sorted(expected)!r} actual={actual_names!r}"
        )
    for name, content in expected.items():
        path = FIXTURE_DIR / name
        if not path.exists():
            problems.append(f"missing fixture: {name}")
            continue
        if path.read_text(encoding="utf-8") != content:
            problems.append(f"stale fixture: {name}")
    return problems


def write_fixtures() -> None:
    FIXTURE_DIR.mkdir(parents=True, exist_ok=True)
    rendered = render_fixture_files()
    for stale in FIXTURE_DIR.glob("*.json"):
        if stale.name not in rendered:
            stale.unlink()
    for name, content in rendered.items():
        (FIXTURE_DIR / name).write_text(content, encoding="utf-8", newline="\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="compare checked-in fixtures with the current Python oracle without writing",
    )
    args = parser.parse_args(argv)
    if args.check:
        problems = check_fixtures()
        if problems:
            for problem in problems:
                print(problem, file=sys.stderr)
            return 1
        print(f"conformance fixtures current: {len(render_fixture_files())} files")
        return 0
    write_fixtures()
    print(f"generated {len(render_fixture_files())} deterministic fixture files in {FIXTURE_DIR.name}/")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
