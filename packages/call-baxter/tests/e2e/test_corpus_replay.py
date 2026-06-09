from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from call_baxter.config import RuntimeFileConfig
from call_baxter.runtime import RuntimeApp, build_runtime
from tests.contracts.fixtures.projection_assertions import projection_counts

CORPUS_DIR = Path(__file__).parent / "fixtures" / "corpus"


def _scenario_files() -> list[Path]:
    return sorted(path for path in CORPUS_DIR.glob("*.json"))


def _build_runtime_for_scenario(tmp_path: Path, scenario: dict[str, Any]) -> tuple[RuntimeApp, Path]:
    tg_db = tmp_path / "tg.db"
    config_path = tmp_path / "config.yml"
    rules_dir = tmp_path / "rules.d"
    rules_dir.mkdir()
    for index, rule in enumerate(scenario.get("rules", []), start=1):
        (rules_dir / f"scenario-{index:02d}.yml").write_text(json.dumps(rule), encoding="utf-8")
    lines = ["plugins:", "  - call_baxter.plugins.system"]
    if scenario.get("config", {}).get("telegram", {}).get("enabled", False):
        lines.extend(
            [
                "  - module: call_baxter.plugins.telegram",
                "    config:",
                "      api_factory: call_baxter.testing.fake_telegram:FakeTelegramApi",
                f'      projection_database_url: "{tg_db}"',
            ]
        )
    lines.extend([f"rules_dir: {rules_dir}", "schedules: []"])
    config_path.write_text("\n".join(lines), encoding="utf-8")
    runtime = build_runtime(RuntimeFileConfig.load(config_path), database_url=tmp_path / "cb.db")
    return runtime, tg_db


def _run_step(runtime: RuntimeApp, step: dict[str, Any]) -> None:
    kind = step["kind"]
    name = step["name"]
    payload = step.get("payload", {})
    if kind == "ingress":
        runtime.run_ingress(name, payload)
        return
    if kind == "poller":
        runtime.run_poller(name, payload)
        return
    raise ValueError(f"unsupported step kind: {kind}")


@pytest.mark.parametrize("scenario_path", _scenario_files(), ids=lambda p: p.stem)
def test_replay_corpus_scenario(tmp_path: Path, scenario_path: Path) -> None:
    scenario = json.loads(scenario_path.read_text(encoding="utf-8"))
    runtime, tg_db = _build_runtime_for_scenario(tmp_path, scenario)

    steps = scenario.get("steps", [])
    for step in steps:
        _run_step(runtime, step)

    assertions = scenario.get("assertions", {})
    event_kinds = {row["kind"] for row in runtime.list_events()}
    for kind in assertions.get("event_kinds_present", []):
        assert kind in event_kinds

    min_counts = assertions.get("projection_min_counts")
    if isinstance(min_counts, dict):
        counts = projection_counts(tg_db)
        for key, minimum in min_counts.items():
            assert counts[key] >= int(minimum)

    expected_actions = assertions.get("action_results", [])
    if isinstance(expected_actions, list):
        actions = runtime.list_actions()
        for expected in expected_actions:
            assert isinstance(expected, dict)
            matches = [
                action
                for action in actions
                if action["kind"] == expected.get("kind")
                and action["status"] == expected.get("status")
                and all(action["args"].get(key) == value for key, value in expected.get("args", {}).items())
            ]
            assert matches, f"missing action result matching {expected!r}; got {actions!r}"

    idempotency = assertions.get("idempotency")
    if isinstance(idempotency, dict):
        repeat_indexes = idempotency.get("repeat_step_indexes", [])
        before = projection_counts(tg_db)
        for index in repeat_indexes:
            _run_step(runtime, steps[int(index)])
        if idempotency.get("stable_projection_counts", False):
            after = projection_counts(tg_db)
            assert after == before
