# Rust Baxter atomic reload parity — P1 lane F

## Scope and authority

`crates/runtime-state` is a **library-only, process-local reload coordinator**. It mirrors the current
Python reload ordering without taking ownership of the daemon loop, plugin processes, or durable
storage.

The authority inspected for this lane is:

- `call_baxter.runtime_state.RuntimeState.prepare_reload` / `commit_reload`;
- `call_baxter.runtime.RuntimeApp.reload`;
- `call_baxter.daemon.app._run_config_reload_loop`;
- `call_baxter.runtime_schedules.ScheduleManager.sync_config` and
  `Database.sync_schedules`;
- the completed P0 Rust protocol/core/store crates and Python-generated conformance corpus;
- `docs/review-2026-09-05.md`, which requires staged validation, schedule reconciliation, then one
  atomic runtime publication.

All four required P0 OCP tasks were `terminal` / `complete` before this lane claimed or wrote its
scope: `RUST-BAXTER-P0-PROTOCOL-01`, `RUST-BAXTER-P0-STORE-01`,
`RUST-BAXTER-P0-CORE-01`, and `RUST-BAXTER-P0-CONFORMANCE-01`.

## Publication model

A published `RuntimeSnapshot` is immutable and contains one coherent revision of:

1. `NormalizedConfigIdentity`: resolved config path when present plus a lowercase SHA-256 identity of
   the already-normalized effective configuration;
2. `CapabilityRegistrySnapshot`: validated protocol manifests and their pinned manifest digests;
3. `RuleSnapshot`: normalized Rust core `RuleSpec` values;
4. `ScheduleConfigSnapshot`: configured schedules normalized to deterministic lexical name order;
5. a process-local `u64` revision.

Readers call `ReloadCoordinator::snapshot()` and receive an `Arc<RuntimeSnapshot>`. The coordinator
holds `RwLock<Arc<RuntimeSnapshot>>`, so the read lock is held only while cloning the `Arc`. A reader
cannot obtain config from one revision and registry/rules/schedules from another through this API.
No mutable registry, rule list, or config object is published independently.

A successful committed reload increments the revision once even when replacement content is
semantically identical. Revision zero is the initial process snapshot. The revision is deliberately
not durable evidence and resets with the process, matching the intent of Python's `_revision`.

## Prepare -> validate -> reconcile plan -> effect -> publish

`RuntimeCandidate` is raw replacement data and is not reader-visible. `prepare_reload` validates the
whole candidate, constructs immutable snapshot components, records the base revision, and creates a
pure `ScheduleReconcilePlan`. Only then does it return `PreparedRuntimeCandidate`, whose fields are
private and which cannot be manufactured into published state by callers.

Preparation validates:

- normalized config identity digest shape;
- every plugin protocol manifest through P0 `ValidateProtocol` plus manifest-digest shape;
- duplicate helper names and duplicate ingress/poller/action capability names across the registry;
- every rule through the P0 core validation slice and duplicate rule IDs;
- schedule name/poller non-empty constraints and positive interval;
- Rust-core unsupported rule variables fail closed rather than publishing a state the current core
  evaluator cannot faithfully evaluate.

The last item is intentionally stricter than pretending P0 core has complete variable parity. Once
core variable/template parity is implemented, that fail-closed guard can be relaxed together with the
relevant conformance vectors.

`commit` serializes commits with a separate mutex. While holding that commit gate it:

1. rejects a prepared candidate if another reload has already advanced its base revision;
2. checks revision increment for overflow **before** side effects;
3. invokes the caller-supplied schedule reconciliation effect;
4. only after successful reconciliation constructs and swaps one complete `Arc<RuntimeSnapshot>`.

Readers continue to see the old immutable `Arc` during preparation and schedule reconciliation.
Preparation failure, stale preparation, revision overflow, or reconciliation failure leaves that old
published `Arc` and revision unchanged.

The in-memory swap is not claimed to be a crash-atomic distributed transaction with a future durable
schedule store. This mirrors the Python boundary: schedule reconciliation is completed before the
process-local runtime publication. A real durable adapter must therefore make its own reconciliation
transaction all-or-nothing.

## Schedule reconciliation is an interface, not Rust write authority

`ScheduleReconcilePlan` carries the complete desired configured-schedule projection. Its effect
contract deliberately mirrors Python `Database.sync_schedules`: atomically upsert all configured
schedules and disable durable rows whose names are absent from the desired projection.

The plan/effect split is important:

- plan construction is pure and occurs during preparation;
- `ScheduleReconcileEffect` is the only side-effect seam;
- an implementation returning `Err` is contractually required to have committed none of the plan;
- this crate contains **no SQLite adapter** and does not depend on the Rust store crate;
- therefore lane F does not make Rust a second Call Baxter database writer.

Python processes duplicate configured schedule names in list order using SQLite `ON CONFLICT UPDATE`,
so the last occurrence wins. `ScheduleConfigSnapshot` normalizes duplicates the same way and stores
the resulting configured rows in lexical name order. Even an equivalent reload still invokes the
reconcile effect before revision publication, matching Python's unconditional `sync_config` call.

## Config-file observation boundary

The daemon polling loop is not ported. `FileSignature` and `classify_config_file_change` are pure
values/functions covering only Python's signature fields:

```text
(st_ino, st_mtime_ns, st_size)
```

Classification distinguishes unchanged, appeared, changed, and disappeared observations. A
disappeared configuration is not a replacement candidate and therefore cannot publish anything;
the caller keeps the current snapshot. A changed or reappeared file may be loaded/normalized by a
future outer runtime and then passed to `prepare_reload`.

This preserves Python's keep-old-on-disappeared and keep-old-on-invalid behavior without introducing
an async filesystem polling loop here.

## Capability/config digest boundary

P0 plugin protocol intentionally deferred the canonical algorithm that calculates a manifest digest,
and Python does not currently expose a canonical effective-config fingerprint. Lane F therefore does
not invent either algorithm. It accepts already-calculated lowercase 64-character SHA-256 identities,
validates their shape, and snapshots them atomically with the corresponding normalized content.
A future canonicalization lane can tighten calculation provenance without changing publication
semantics.

## Concurrency and failure verification

The crate tests include:

- prepared candidates remain invisible until commit;
- invalid preparation preserves the exact old `Arc` and revision;
- reconciliation failure preserves the exact old `Arc`, revision, and in-memory fake schedule state;
- semantically equivalent successful reload still advances revision exactly once;
- a stale prepared candidate is rejected before its schedule effect runs;
- six concurrent readers racing 400 committed replacements never observe mixed config/plugin/rule/
  schedule generations;
- duplicate schedule normalization is last-one-wins;
- inode-only, mtime-ns-only, and size-only changes are all classified as changes;
- appearance, unchanged missing/present, and disappearance are classified separately;
- disappearance leaves the current published snapshot untouched.

The schedule tests use only an in-memory fake implementing `ScheduleReconcileEffect`; no database or
external process is invoked.

## Verification commands

Run from the repository root:

```text
cargo fmt --check --manifest-path services/rust-baxter/crates/runtime-state/Cargo.toml
cargo test --manifest-path services/rust-baxter/crates/runtime-state/Cargo.toml
cargo clippy --manifest-path services/rust-baxter/crates/runtime-state/Cargo.toml --all-targets -- -D warnings
```

During lane-F verification the live workspace `Cargo.lock` did not yet contain the new wildcard-member
package. `cargo test --locked` therefore correctly refused to continue. Because that shared lockfile
is outside lane F's exclusive write scope, it was left untouched. `cargo fmt --check` ran against the
live crate; `cargo test --offline` and `cargo clippy --offline --all-targets -- -D warnings` ran against
an exact temporary copy of the Rust workspace with a temporary regenerated lockfile. All eight tests
passed and strict Clippy was clean. The workspace/lock owner must reconcile `Cargo.lock` when the P1
wildcard crates are integrated; lane F must not do that opportunistically.

No root workspace manifest or lockfile, sibling crate, Python source, daemon code, conformance
fixture, HTTP server, Telegram/social integration, or durable writer is part of this lane.
