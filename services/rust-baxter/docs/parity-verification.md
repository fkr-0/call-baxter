# Rust Baxter parity verification

`rust-baxter-parity` is a read-only, fail-closed cutover gate between the Python-authoritative
Call Baxter runtime and the Rust P0 compatibility crates. It is deliberately not a migration tool,
daemon, scheduler, plugin runner, or second writer.

## Authority and single-writer invariant

- The checked-in corpus under `services/rust-baxter/conformance/fixtures/` is generated from the
  Python runtime and remains the behavioral authority.
- Python and Rust MUST NOT be peer durable writers. Python remains the sole writer until a
  separately authorized, quiesced single-writer cutover transfers ownership.
- The parity verifier cannot initialize, migrate, repair, enable writes on, or write SQLite.
- Current SQLite is opened only by `call_baxter_store::ReadOnlyStore::open_read_only`, which uses
  SQLite read-only/query-only protections. Lane G contains no direct `rusqlite` dependency.
- `writer_cutover_eligible` is true only when every required vector passes, no required vector is
  unsupported, no required canonicalization finding exists, and an explicitly supplied current
  database validates read-only.

An `unsupported` result is therefore a gate failure, not a warning or implicit pass.

## Covered vectors

The verifier checks the corpus without regenerating or rewriting it:

- fixture SHA-256 integrity against `manifest.json`;
- normalized `EventEnvelope` and `RuleSpec` JSON round-trips;
- rule ordering (descending priority, then lexical rule id);
- Python `fnmatch` compatibility vectors;
- exact source and shallow top-level attribute matching;
- conflict groups and cancel propagation;
- rate-limit canonical keys and inspect-mode decisions;
- top-level action-plan index/kind preservation;
- policy evaluator, database-schema, and action-evidence fingerprint versions;
- Python/Rust canonical evidence JSON bytes and action-evidence fingerprint;
- Python helper-versus-stored evidence digest consistency;
- normalized rule ordering used by the Python rule-set fingerprint fixture.

The report also emits explicit required `unsupported` vectors for P0 semantics that do not yet
exist in the Rust authority surface:

- variable dependency ordering/rendering and validation;
- recursive `on_success` / `on_error` follow-up rendering/execution;
- the Python-compatible rule-set fingerprint digest itself.

Lane G intentionally does not reimplement those semantics locally merely to make the gate green.
They belong in the Rust semantic authority crate and must later turn the corresponding parity
vectors from `unsupported` into real comparisons.

## Canonicalization scan

Every checked-in JSON fixture is lexically scanned outside JSON strings, in addition to normal
`serde_json` parsing. Findings contain deterministic source plus `line:N:column:N` locations and
the original numeric lexeme. The scanner reports:

- decimal floating-point numbers;
- exponent-form numbers separately (and also as floating-point numbers);
- integers outside the store's proven `i64`/`u64` domain;
- bare `NaN`, `Infinity`, and `-Infinity` tokens;
- malformed JSON with parser location/message.

The corpus intentionally contains `1.5` as the Python `float_invalid` rate-limit-key adversarial
vector. That finding is reported but is not itself a cutover blocker because it is a semantic
negative-test input, not canonical action evidence. Unsupported numbers or malformed JSON in the
canonical evidence fixture are required findings and fail the gate.

### Current SQLite boundary

The P0 `ReadOnlyStore` currently exposes schema validation and named action-evidence fingerprint
verification, but it does **not** expose read-only enumeration/raw JSON evidence needed to locate
all floats, exponent forms, oversized integers, or malformed JSON in a current database. The lane
contract forbids bypassing that API with direct SQLite access. Consequently
`database.current.canonicalization_scan` is a required `unsupported` vector until the store API
gains an appropriate read-only evidence-inspection surface.

`CB_DATABASE_URL` was unset during the 2026-09-05 lane verification. The only matching database
inside the checkout was `packages/call-baxter/examples/call-baxter.db`; it is an example artifact,
not evidence that it is the current runtime database, so the verifier does not silently adopt it.
An explicit read-only probe classified that example database as incompatible schema version `0`
(the P0 store supports version `9`). The checked-in-corpus run therefore reports
`database.current.compatibility` as required `unsupported`; it never guesses a current database
path.

## CLI

From `services/rust-baxter/`:

```text
cargo run --manifest-path crates/parity/Cargo.toml --bin rust-baxter-parity
```

To validate a known current database without mutation:

```text
cargo run --manifest-path crates/parity/Cargo.toml --bin rust-baxter-parity -- \
  --database /existing/path/call-baxter.db \
  --action-ref act:known-evidence-ref
```

`--action-ref` is repeatable. Each supplied action is checked via the Rust store API and classified
as pass, fail (digest mismatch/error), or unsupported (legacy evidence unavailable). The CLI emits
exactly one deterministic JSON document on stdout and does not write a report file itself.

## Report contract

The report schema is `rust-baxter-parity-report/1`. Stable top-level fields include:

- `overall_gate`: `pass` or `fail`;
- `writer_cutover_eligible`: hard boolean cutover gate;
- `single_writer_invariant`: explicit false values for peer-writer/write capabilities;
- `summary`: pass/fail/unsupported counts, including required failure counts;
- `canonicalization_scan`: exact findings and counts;
- `database`: read-only validation mode and requested action refs;
- `vectors`: deterministically id-sorted required vector results with optional expected/actual JSON.

There is no timestamp, random identifier, host fingerprint, or implicit current path in output.
For the same corpus/database bytes and arguments, output is byte-stable.

## 2026-09-05 qualification

Commands run from `services/rust-baxter/`:

```text
rustfmt --edition 2024 \
  crates/parity/src/lib.rs \
  crates/parity/src/main.rs \
  crates/parity/src/scan.rs \
  crates/parity/src/semantic.rs

cargo fmt --check --manifest-path crates/parity/Cargo.toml
cargo test --manifest-path crates/parity/Cargo.toml
cargo clippy --manifest-path crates/parity/Cargo.toml --all-targets -- -D warnings
```

Tests include:

- two independently generated checked-in reports compare byte-for-byte equal;
- one Python `fnmatch` expected result is mutated in memory and the semantic vector/gate fail;
- one Python evidence digest is mutated in memory and the evidence vector/gate fail;
- numeric scanning identifies float, exponent-form, and `u64`-overflow examples with locations;
- the single-writer invariant is asserted false for every write-enabling capability.

The checked-in fixture-only CLI run was repeated and byte-compared successfully. Its SHA-256
(including the CLI's trailing newline) was:

```text
d55f70b87e75c20c222d1818f27ff41ebf1592bd65d392eebdeb4f3584c9f5d1
```

Current fixture-only result: `49 pass`, `0 fail`, `10 unsupported`, `overall_gate=fail`, and
`writer_cutover_eligible=false`. The one fixture float finding is the intentional non-evidence
`float_invalid` rate-limit vector and `required_findings=0`.

This is the intended fail-closed state: the verifier demonstrates substantial P0 parity without
claiming writer-cutover eligibility before variables/follow-ups/rule-set fingerprinting and the
current-evidence inspection API are complete and a real current database is explicitly checked.
