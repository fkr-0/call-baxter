# Production Rust scheduler cutover

This runbook covers the **scoped scheduler cutover** only. It does not authorize a global Rust
writer takeover of Call Baxter.

## Ownership boundary

During this transitional mode:

| Durable/runtime domain | Owner |
| --- | --- |
| `schedules` reconciliation | Rust |
| `schedule_claims` claim/renew/finalize | Rust |
| `plugin_state/system.schedule_backoff` | Rust |
| poller implementation and EventBus publication | Python |
| events, rules, actions, rate limits, evidence | Python |
| event/action retention deletion | **not transferred yet** |

The Rust runtime therefore rejects a scheduler projection with `retention.enabled: true`. Retention
must remain disabled while Python owns event/action durability. This preserves one logical owner per
durable domain rather than creating a Python/Rust peer-writer path.

Rust never initializes or migrates the database. The configured database must already be a valid
Call Baxter schema-v9 file accepted by the read-only compatibility inspector.

## Safety properties

- `CALL_BAXTER_SCHEDULER_WRITER=rust` is accepted only together with the explicit versioned
  `CALL_BAXTER_RUST_SCHEDULER_CUTOVER_ACK=rust-baxter-scheduler-cutover/1`. This prevents an
  accidental environment-only ownership flip. In that acknowledged mode Python keeps schedule
  configuration in memory but prevents schedule reconciliation, due execution, retention execution,
  and manual scheduler writes.
- Python and Rust use the same `<database>.scheduler-writer.lock` advisory lock.
- Rust holds that lock for its daemon lifetime. A standalone Rust tick also acquires the same lock.
- Rust refuses startup unless Python advertises both `scheduler_writer: rust` and
  `cutover_ack: rust-baxter-scheduler-cutover/1` through `/v1/runtime/scheduler-config`.
- Rust re-fetches the projection each tick. Changing Python back to `scheduler_writer: python` causes
  Rust to terminate instead of continuing with stale authority.
- A poller invocation is one HTTP attempt. The adapter has no retry loop and HTTP redirects are
  disabled, so a 307/308 cannot replay a POST.
- Lease loss suppresses emitted refs and scheduler backoff mutation even if the Python poller returned
  success.

## Pre-cutover gate

Before touching production state:

```text
Python package:
  ruff clean
  mypy clean
  full pytest green

Rust workspace:
  cargo fmt --check --all
  cargo clippy --workspace --all-targets -- -D warnings
  cargo test --workspace
```

Also verify:

1. the Python daemon and Rust scheduler use the **same canonical database file**;
2. the database reports schema version 9;
3. `retention.enabled` is false in the active config;
4. the Python daemon endpoint is reachable only over the intended trusted transport;
5. if `CALL_BAXTER_API_KEY` is used by Python, the same token is supplied to Rust;
6. there is no unresolved or ambiguous in-flight scheduled mutation.

Do not delete a surviving schedule claim merely to make cutover proceed. A claim that remains after a
supposedly graceful quiesce is recovery evidence and must be investigated.

## Cut over Python scheduler ownership to Rust

### 1. Quiesce Python scheduling

Stop any existing Rust scheduler first. Restart the Python daemon with its scheduler writer still
Python-owned but automatic ticking disabled:

```sh
export CALL_BAXTER_SCHEDULER_WRITER=python
export CALL_BAXTER_SCHEDULER_ENABLED=false
```

Let any already-running poller complete before stopping the old daemon. Confirm `schedule_claims` is
empty. If it is not empty, stop and resolve the ambiguous execution instead of forcing ownership.

### 2. Restart Python as the EventBus/control-plane authority

Set:

```sh
export CALL_BAXTER_SCHEDULER_WRITER=rust
export CALL_BAXTER_RUST_SCHEDULER_CUTOVER_ACK=rust-baxter-scheduler-cutover/1
```

Start `call-baxterd` against the same configuration and database. Automatic config reload may remain
enabled: Python reloads the in-memory projection but does not persist schedules while Rust owns the
scheduler domain.

Check the projection:

```text
GET /v1/runtime/scheduler-config

schema:            call-baxter-scheduler-projection/1
scheduler_writer:  rust
cutover_ack:        rust-baxter-scheduler-cutover/1
retention.enabled: false
```

Manual Python scheduler mutation endpoints must return HTTP 409 in this mode.

### 3. Start the Rust scheduler daemon

From `services/rust-baxter`:

```sh
export RUST_BAXTER_DATABASE=/absolute/path/to/call-baxter.db
export RUST_BAXTER_EVENTBUS_URL=http://127.0.0.1:8943
export CALL_BAXTER_API_KEY='...'        # when Python requires it
export RUST_BAXTER_SCHEDULER_TICK_SECONDS=1
export RUST_BAXTER_EVENTBUS_TIMEOUT_SECONDS=120

cargo run --locked -p rust-baxter-runtime
```

Startup fails closed if the schema is incompatible, the projection does not carry the matching
versioned cutover acknowledgement, the projection still says `python`, retention is still enabled,
or the scheduler writer lock is already held.

### 4. Verify the live handover

Check all of the following:

```text
<database>.scheduler-writer.lock
  contains writer=rust and the live Rust PID

Python access log
  GET  /v1/runtime/scheduler-config          -> 200
  POST /v1/pollers/<name>/run                -> 200 for due pollers

SQLite
  schedules.last_run_at advances
  schedule_claims returns to zero after completed runs
  expected events are persisted by Python's EventBus
```

A second Python or Rust scheduler owner must fail to acquire the writer lock.

## Roll back to Python scheduling

Rollback reverses ownership; it never enables both implementations as scheduler peers.

1. Send SIGINT/SIGTERM to the Rust scheduler and wait for clean exit.
2. Verify the scheduler writer lock is acquirable after Rust exits.
3. Verify `schedule_claims` is empty. If not, treat the execution as ambiguous/recovery-required.
4. Stop the Python daemon running with `CALL_BAXTER_SCHEDULER_WRITER=rust`.
5. Restart Python with:

   ```sh
   export CALL_BAXTER_SCHEDULER_WRITER=python
   export CALL_BAXTER_SCHEDULER_ENABLED=true
   ```

6. Verify Python schedule reconciliation succeeds and due execution resumes.

The existing `last_run_at` values are preserved by schedule reconciliation, so rollback does not
intentionally replay all configured schedules immediately.

## Failure interpretation

| Symptom | Meaning / action |
| --- | --- |
| Rust rejects a missing/mismatched `cutover_ack` | the versioned ownership handoff was not explicitly acknowledged; do not start the writer |
| Rust says projection writer is `python` | authority was not transferred; do not retry writes |
| Rust says writer lock already held | another scheduler mutation/owner is active; identify it |
| Rust rejects retention | event/action ownership has not moved; disable retention for this cutover |
| poller HTTP timeout/error | one attempt failed; do not manually replay an externally mutating poller without its own recovery proof |
| lease lost before completion | emitted refs are withheld; inspect claim history and external side effects |
| Python scheduler endpoint returns 409 | expected while Rust owns scheduler durability |

## Scope that remains intentionally out of cutover

This runbook does **not** authorize Rust to become the event/action/rate-limit/evidence writer, does
not enable generic action retries, and does not make the global parity report's
`writer_cutover_eligible` gate pass. Those domains require their own parity evidence and explicit
ownership transfer.
