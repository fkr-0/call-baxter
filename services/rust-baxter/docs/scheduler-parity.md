# Rust Baxter scheduler parity — P1 lane E

## Scope and authority boundary

This lane implements **library-only scheduler state-machine semantics**. It deliberately does not
grant Rust durable-write authority. Python remains the sole production SQLite writer.

The Rust scheduler crate contains:

- typed schedule, execution-control, next-run, lease-claim, completion, and retention models;
- an injected `Clock` boundary so due/claim/heartbeat/finalization/retention decisions are
  deterministic;
- pure due and claim decision functions;
- an abstract `SchedulerStorage` port whose mutation methods specify the atomic ownership checks a
  later single-writer implementation must provide;
- a coordinator that performs claim/heartbeat/poller/finalization transitions without any retry
  loop;
- a process-local `LeaseHeartbeat` worker matching Python's interruptible heartbeat wait, 50ms
  minimum interval, definitive lost-lease handling, transient warning recovery, and bounded join
  intent;
- a synchronous caller-provided poller seam, including a helper that runs one claimed poller exactly
  once while the heartbeat worker is active.

There is **no production storage implementation** in this crate. The only mutating storage
implementation remains in-memory test code. There is no production SQLite writer, daemon, HTTP
surface, subprocess execution, or external action path.

## Python behavior proven in Rust

The parity target is `runtime_schedules.py`, `runtime_leases.py`, and the schedule claim methods in
`store/db.py`.

### Due and claim state

- Disabled schedules are never due.
- A schedule with no `last_run_at` is due immediately unless backoff or a live claim blocks it.
- With a prior run, due becomes true exactly at `last_run_at + interval`; it does not run early.
- Error backoff blocks a due run only while `now < backoff_until`; the exact boundary is eligible.
- A stored lease blocks another owner only while `lease_expires_at > now`; the exact expiry boundary
  may be reclaimed.
- Claim attempts are modeled as atomic storage-port operations. The port contract requires the
  implementation to re-check due/backoff/current-claim state before publishing a new claim.
- Owner tokens are opaque caller-provided identities in this phase, which makes deterministic tests
  possible without creating a random-token authority inside the library.

### Lease and heartbeat configuration

Rust matches the Python calculations:

```text
execution lease:
  configured -> max(1s, configured)
  default    -> max(300s, 2 * schedule interval)

heartbeat:
  configured -> max(50ms, min(configured, lease / 3))
  default    -> max(50ms, min(30s, lease / 3))
```

Configured non-finite values fail closed in Rust instead of being admitted into `Duration`; this is
not claimed as Python malformed-config parity.

### Renewal and finalization ownership

- Heartbeat renewal succeeds only when the stored owner token still matches **and** the existing
  lease expiry is strictly later than the renewal instant.
- Renewal extends from the heartbeat instant by the original execution lease duration, matching the
  Python heartbeat closure that captures the lease duration chosen at claim time.
- Finalization succeeds only when owner token matches and stored expiry is strictly later than the
  completion instant.
- A successful finalization advances `last_run_at` and removes the claim in the test storage model.
- Wrong-owner and expired-owner finalization fail without advancing run state.

### Lost-lease result semantics

The coordinator always asks storage to finalize the claim after the caller reports the poller result.
Apparent execution success is not enough to emit scheduler success evidence:

- if heartbeat state says the lease was lost, or
- if finalization cannot prove current ownership,

then `emitted_refs` are withheld and the result error becomes exactly:

```text
schedule execution lease lost before completion
```

The lost-lease path performs **no schedule-backoff mutation**. This covers both apparent poller
success and poller failure, and preserves the Python rule that a worker which cannot prove ownership
cannot clear or overwrite newer shared backoff state.

### Heartbeat worker and synchronous poller boundary

`LeaseHeartbeat` now mirrors the operational shape of Python `runtime_leases.LeaseHeartbeat` without
creating a daemon loop:

- heartbeat thread creation is fallible rather than panic-based; failure is converted into a
  claimed execution failure and still goes through ownership finalization/backoff semantics;
- idle waits are interruptible, so shutdown does not wait for a long heartbeat interval;
- the effective interval is never below 50ms;
- `Ok(false)` from renewal permanently marks the heartbeat lost and stops the worker;
- renewal errors are recorded as `TypeName: message` warnings but do not by themselves invalidate
  ownership;
- a later successful renewal clears the prior warning, matching Python's `last_error = None`;
- shutdown waits at most `max(1s, 2 * interval)` for a renewal already in progress; an overrun worker
  is detached, while finalization remains the authoritative ownership proof;
- `execute_claimed_with_heartbeat` invokes the supplied poller once while this worker is live, then
  stops heartbeat activity and finalizes the claim;
- the simpler `execute_claimed` seam provides the same one-shot poller mapping for callers that
  already maintain heartbeat state externally.

A successful owned finalization carries the latest heartbeat warning into
`lease_heartbeat_warning`. Lost ownership suppresses both emitted refs and heartbeat-warning success
metadata, exactly as the Python scheduler substitutes the lost-lease error.

### Error backoff

- A finalized execution failure enters configured positive `error_backoff_seconds` only after
  ownership finalization succeeds.
- Zero/negative/unset error backoff adds no new backoff.
- A finalized successful run clears prior schedule backoff.
- A lost-lease failure does not enter backoff as though the worker still owned the schedule.

### Retention cadence

- Disabled retention never runs, even with `force=true`, matching Python's first guard.
- With no prior cleanup timestamp, enabled retention is immediately eligible.
- Otherwise cleanup is eligible only when the full configured interval has elapsed.
- Cleanup at one microsecond before the interval boundary is rejected; the exact boundary is
  accepted.
- The cleanup timestamp is recorded only after the storage port reports pruning success.
- `force=true` deliberately bypasses interval cadence but not the enabled guard, matching Python.

## Deterministic verification coverage

`crates/scheduler/tests/scheduler.rs` covers:

- competing claims and reclaim at exact expiry;
- heartbeat renewal and non-revival at exact expiry;
- owner mismatch;
- lease expiry during completion;
- lost lease after an apparently successful poller return, including suppression of emitted refs;
- finalized execution failure and configured error backoff;
- lost-lease failure not mutating backoff;
- successful finalized run clearing prior backoff;
- retention cleanup cadence and exact boundary;
- configured/default lease and heartbeat minimum/cap boundaries;
- exact schedule due boundary and disabled schedules;
- pure claim decisions remaining mutation-free;
- transient heartbeat errors surviving as warnings rather than false lease loss;
- later successful heartbeat renewal clearing a transient warning;
- process-local background heartbeat renewal and definitive `false` loss;
- immediate shutdown of an idle heartbeat even with a 30-second interval;
- one-shot synchronous poller invocation with no retry;
- one-shot poller execution while the background heartbeat worker is live;
- a test-only SQLite `SchedulerStorage` implementation installed against the checked-in Python
  schema v9, exercising `BEGIN IMMEDIATE` schedule sync/claim/finalization transactions;
- real-schema owner mismatch and exact-expiry rejection;
- persisted `system.schedule_backoff` state through `plugin_state`, including successful-run
  clearing after a prior finalized failure;
- last-duplicate-wins schedule reconciliation plus stale-row disable behavior;
- reconciliation rollback when a later desired row fails validation after an earlier upsert;
- Python retention cutoffs against `events.received_at` / `actions.created_at` and the real
  `ON DELETE SET NULL` action-event foreign key;
- persisted `system.retention/last_cleanup_at` cadence state;
- `schedule_claims` cascading away when its schedule row is deleted.

### Test-only SQLite contract

`crates/scheduler/tests/sqlite_port.rs` is deliberately the only SQLite writer added by this
follow-up. It opens `:memory:`, installs the repository's actual Python `store/schema.sql`, sets
`user_version=9`, enables foreign keys, and realizes `SchedulerStorage` solely inside the integration
test binary. `rusqlite` and `serde_json` are therefore **dev-dependencies only**.

The test adapter uses the same important transaction/predicate shape as Python:

```text
sync / claim / finalize / prune: BEGIN IMMEDIATE
claim blocked while:             lease_expires_at > now
renew allowed while:             owner matches AND lease_expires_at > now
finalize allowed while:          owner matches AND lease_expires_at > completed_at
retention event cutoff:          received_at < now - events_days
retention action cutoff:         created_at < now - actions_days
```

Its timestamp codec intentionally lives in the test file and only normalizes UTC microsecond ISO
strings generated by the fixture. It is evidence for SQL state-machine compatibility, not a
production persisted-time parser.

## Production scheduler adapter and remaining boundaries

The scheduler state machine now has a production adapter in `crates/runtime`:

- `SqliteSchedulerStore` opens only an existing schema-v9 database after the read-only compatibility
  gate succeeds; it never initializes or migrates a database;
- schedule reconciliation, claims, renewal, finalization, scheduler backoff, and ISO-8601 persisted
  timestamp handling use the real Python schema;
- `HttpEventBusAdapter` invokes Python's existing EventBus/control plane exactly once per poller
  attempt, with redirects disabled and no generic retry loop;
- `SchedulerRuntime` provides both fenced standalone ticks and a Tokio daemon loop that holds the
  shared scheduler-writer fence for its lifetime;
- Python advertises the validated in-memory scheduler projection while refusing scheduler mutations
  when `CALL_BAXTER_SCHEDULER_WRITER=rust`.

This is a **scoped scheduler ownership transfer**, not the global writer cutover. Python remains the
writer for events, actions, rules/rate-limit consequences, and evidence. In particular, the
transitional Rust runtime rejects `retention.enabled: true`: event/action deletion is not transferred
while Python still owns those rows. The pure scheduler crate retains retention parity tests so that
behavior is qualified for a later ownership transfer without enabling it prematurely in production.

Still intentionally deferred:

- global event/action/rate-limit/evidence durable ownership;
- external-process plugin execution as the primary production plugin boundary;
- generic action retries or replay authority after ambiguous external mutation;
- broader malformed-config coercion beyond the fail-closed execution controls already qualified;
- a passing global `writer_cutover_eligible` parity gate.

The concrete cutover and rollback sequence is documented in
`docs/production-scheduler-cutover.md`.

## Workspace-lock integration

This follow-up explicitly claimed the shared lockfile and reconciled the wildcard Rust workspace. The
lock now contains `core`, `parity`, `plugin-protocol`, `runtime-state`, `scheduler`, and `store`; no
root manifest change was required.

The integrated workspace now includes `runtime` alongside the pure parity crates and passes:

```text
cargo test --locked --workspace
cargo clippy --locked --workspace --all-targets -- -D warnings
cargo fmt --check --all
```

That run includes the P0 protocol/core/store crates, P1 runtime-state and parity crates, the
scheduler crate, and the production scheduler runtime together. The parity crate's peer-writer safety
test remains green: the runtime's authority is explicitly scoped to the scheduler durability domain
and guarded by the shared writer fence; it does not grant global Rust durable mutation authority.

