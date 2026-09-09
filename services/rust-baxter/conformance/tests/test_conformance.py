from __future__ import annotations

import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True

CONFORMANCE_DIR = Path(__file__).resolve().parents[1]
if str(CONFORMANCE_DIR) not in sys.path:
    sys.path.insert(0, str(CONFORMANCE_DIR))

import generate  # noqa: E402


def test_checked_in_fixtures_match_python_oracle() -> None:
    expected = generate.render_fixture_files()
    actual_names = sorted(path.name for path in generate.FIXTURE_DIR.glob("*.json"))
    assert actual_names == sorted(expected)
    for name, content in expected.items():
        assert (generate.FIXTURE_DIR / name).read_text(encoding="utf-8") == content


def test_required_semantic_coverage_is_present() -> None:
    fixtures = {
        path.name: json.loads(path.read_text(encoding="utf-8"))
        for path in generate.FIXTURE_DIR.glob("*.json")
    }

    matching = fixtures["ordering_and_matching.json"]
    assert matching["ordering"]["ordered_ids"] == ["middle", "alpha", "zeta", "low"]
    assert {case["name"] for case in matching["fnmatch_kind_cases"]} >= {
        "star_matches_dotted_suffix",
        "question_mark",
        "bracket_class",
        "negated_bracket_class",
    }
    assert {case["name"] for case in matching["source_and_shallow_attrs_cases"]} >= {
        "source_exact_match",
        "nested_dict_is_exact_not_recursive_subset",
    }

    policy_names = {case["name"] for case in fixtures["policy_evaluation.json"]["scenarios"]}
    assert policy_names >= {
        "conflict_group_winner_and_skip",
        "cancel_propagation_stops_after_first_matching_decision",
        "rate_limit_selected",
        "rate_limited",
        "rate_limit_key_missing",
        "rate_limit_key_invalid_bool",
        "rate_limit_key_invalid_null",
    }

    variables = fixtures["variables.json"]
    assert variables["validation_cases"]["undefined_variable_reference"]["ok"] is False
    assert variables["validation_cases"]["cycle"]["ok"] is False

    followups = fixtures["action_followups.json"]
    assert followups["success_parent"]["executed_invocations"][1]["kind"] == "follow.success"
    assert followups["error_parent"]["executed_invocations"][1]["kind"] == "follow.error"

    fingerprints = fixtures["fingerprints.json"]
    assert fingerprints["metadata"]["policy_evaluator_version"] == "policy-evaluator/1"
    assert fingerprints["action_evidence_fingerprint"]["status"] == "valid"
    assert fingerprints["action_evidence_fingerprint"]["helper_output"].startswith(
        "action-evidence-fingerprint/1:sha256:"
    )


def test_fixtures_do_not_embed_host_paths() -> None:
    forbidden = [str(generate.REPO_ROOT), "/home/", "\\Users\\"]
    for path in generate.FIXTURE_DIR.glob("*.json"):
        content = path.read_text(encoding="utf-8")
        for marker in forbidden:
            assert marker not in content, f"host path marker {marker!r} found in {path.name}"


def test_manifest_declares_side_effect_free_oracle_contract() -> None:
    manifest = json.loads((generate.FIXTURE_DIR / "manifest.json").read_text(encoding="utf-8"))
    contract = manifest["side_effect_contract"]
    assert contract == {
        "external_network_or_http": False,
        "production_plugins_loaded": False,
        "telegram_mastodon_bluesky_x": False,
        "temporary_sqlite_only": True,
    }
