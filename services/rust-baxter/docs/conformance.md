# Rust Baxter Python-authoritative conformance corpus

## Purpose

`services/rust-baxter/conformance/` freezes current Call Baxter Python behavior as deterministic
JSON vectors for the Rust parity program. The Python package under `packages/call-baxter` remains the
behavioral authority; the generator does not modify it.

This lane is deliberately side-effect free. The generator uses pure model/rule/template helpers,
fixed-time policy inspection, pure in-process fixture executors, and temporary SQLite databases only.
It does not load production plugins and does not call Telegram, Mastodon, Bluesky, X, HTTP services,
or other external integrations.

## Layout

```text
services/rust-baxter/
├── conformance/
│   ├── generate.py
│   ├── fixtures/
│   │   ├── action_followups.json
│   │   ├── fingerprints.json
│   │   ├── manifest.json
│   │   ├── normalized_shapes.json
│   │   ├── ordering_and_matching.json
│   │   ├── policy_evaluation.json
│   │   └── variables.json
│   └── tests/
│       └── test_conformance.py
└── docs/
    └── conformance.md
```

`manifest.json` records the corpus version, fixed clock, current Python evaluator/evidence/schema
versions, SHA-256 hashes of the authoritative Python source files used by the generator, and hashes of
each generated fixture. It intentionally contains no generation timestamp or absolute host path.

## Fixture coverage

| Fixture | Python behavior frozen for Rust parity |
| --- | --- |
| `normalized_shapes.json` | `EventEnvelope` and `RuleSpec` normalized Pydantic JSON shapes, including defaults, actions, conflict group, rate limit, variables, and cancellation flag |
| `ordering_and_matching.json` | descending priority + lexical rule ID ordering; Python `fnmatch` `*`, `?`, bracket/range/negated classes and dotted kinds; exact source matching; disabled rules; shallow exact top-level attrs behavior |
| `policy_evaluation.json` | conflict winner/skipped outcomes; `cancel_propagation`; canonical `int:<n>` / `str:<s>` rate keys; bool/null/empty/float/list rejection; selected/rate-limited/missing/invalid outcomes using a fixed timestamp and explicit rate-limit snapshots; decision-input evidence |
| `variables.json` | valid variable dependency rendering; undefined variable references; action references to undefined variables; cycle rejection; strict unresolved event-attribute failure at render time |
| `action_followups.json` | real `ActionRunner` success/error branch selection with pure executors; parent-result template rendering; variable/event rendering; exact unresolved result-output behavior; literal (non-rendered) `subject_ref`; deterministic action refs from temporary DBs |
| `fingerprints.json` | `policy-evaluator/1` metadata; database schema version; rule-set fingerprint normalization/order; complete canonical action-evidence fingerprint input, compact UTF-8 canonical JSON text, Python helper output, persisted output, and integrity status |

## Regeneration

Run from the repository root:

```sh
cd packages/call-baxter
PYTHONDONTWRITEBYTECODE=1 uv run --extra dev \
  python ../../services/rust-baxter/conformance/generate.py
```

The generator rewrites only `services/rust-baxter/conformance/fixtures/*.json`. JSON is UTF-8,
pretty-printed with sorted object keys and one trailing newline. Behavioral canonical JSON used for
fingerprints remains the Python runtime's compact sorted-key form and is captured explicitly inside
the fingerprint fixture.

Check the checked-in corpus without writing:

```sh
cd packages/call-baxter
PYTHONDONTWRITEBYTECODE=1 uv run --extra dev \
  python ../../services/rust-baxter/conformance/generate.py --check
```

Run the conformance-specific tests:

```sh
cd packages/call-baxter
PYTHONDONTWRITEBYTECODE=1 uv run --extra dev \
  python -m pytest -q ../../services/rust-baxter/conformance/tests
```

## Determinism contract

The corpus fixes event and receipt timestamps, uses deterministic rule/action/event identifiers, and
never serializes temporary-database locations. Policy rate limits are evaluated in `inspect` mode
against snapshots supplied by the fixture rather than live mutable state. Action-chain examples use a
fresh temporary SQLite DB per scenario and a deterministic database clock; only semantic rows exposed
by the Python store API are captured, not physical temporary paths.

A regeneration is expected to be byte-identical when the authoritative Python semantics have not
changed. If a Python oracle source hash changes but fixture output does not, the manifest still records
the source change so reviewers can decide whether the corpus requires new vectors.

## Evidence fingerprint fixture

The evidence example is produced by an actual Python `RuleEngine.publish_event` invocation against a
temporary database and a pure `evidence.echo` executor. The generator then reads the persisted event,
selected policy outcome, action lineage/args/result/provenance and assembles the documented canonical
input shape. Generation fails unless the SHA-256 of that canonical UTF-8 JSON equals both the private
Python `Database._action_evidence_fingerprint` helper result and the digest persisted by
`finish_action`.

This makes the checked-in canonical input useful to Rust without treating a copied fingerprint
algorithm in the generator as independent authority.

## Boundaries and intentionally deferred semantics

The corpus targets deterministic pure/shadow semantics needed before Rust owns durable writes. It does
not exercise real external executors, scheduler leases, daemon HTTP/auth/reload behavior, or production
plugin loading. Those surfaces are intentionally excluded because invoking them would violate this
lane's side-effect-free contract or belongs to later migration phases.

Parallel action execution is also not used as a golden ordering fixture: the Python implementation
uses a thread pool and completion/side-effect ordering is not a suitable deterministic JSON contract.
The normalized rule shape still captures `execution_mode`, while later Rust parity tests should verify
the documented condition for parallel planning separately without asserting thread completion order.

Full historical replay eligibility is not duplicated here because it is tightly coupled to durable
recorded provenance, executor contracts, action-chain topology, and corruption classifications. The
canonical evidence input/output needed by the store/parity lanes is captured, while replay analysis
should consume persisted read-only databases in the later shadow phase.
