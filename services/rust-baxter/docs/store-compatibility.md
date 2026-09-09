# Rust Baxter store compatibility — P0 lane C

## Scope and gate

This crate is a **read-only compatibility inspector** for the current Python Call Baxter SQLite
store. It is not a writer and it is not a migration implementation. Rust durable writes remain
gated on a later parity/cutover phase.

The implementation was derived from:

- `packages/call-baxter/src/call_baxter/store/db.py` (observed SHA-256
  `295439655aaaff70f741e26d21d9406a80f8f2eff8f79a74161eef5180ddd98c` during this pass);
- `packages/call-baxter/src/call_baxter/store/schema.sql` (observed SHA-256
  `a891c5ca70adfcac01e9f2ee59b16f0bd2cb7e0c8e2cd0f40756a8fed0d4c837`);
- the `ActionExecutionContract`, `ActionAuthorizationContext`, and
  `ActionExecutionProvenance` models in `models.py`;
- `services/rust-baxter/docs/review-2026-09-05.md`.

Only SQLite `PRAGMA user_version = 9` is accepted. Version `0` and older schema versions are not
silently initialized/upgraded; version `10+` is rejected as newer/unsupported. This is deliberately
stricter than the Python migration owner.

## Read-only open contract

`ReadOnlyStore::open_read_only` requires an already-existing regular filesystem file and opens it
with SQLite `SQLITE_OPEN_READ_ONLY`. It then applies only connection-local safety settings:

- `busy_timeout = 5000 ms`, matching the Python connection timeout/busy timeout;
- `foreign_keys = ON`, matching Python;
- `query_only = ON` as a second write guard.

It does **not** create parent directories, create a database, execute `schema.sql`, run `ALTER TABLE`,
set `user_version`, or execute `PRAGMA journal_mode = WAL`.

The compatibility check validates the current evidence-bearing shape for:

- `events`, including rule-set/policy evaluator provenance;
- `rule_policy_outcomes`, including `details_json` and `decision_input_json`;
- `actions`, including event/rule/chain attribution, execution provenance, fingerprint version, and
  fingerprint;
- the current foreign-key edges used by those evidence records.

Required columns are checked for their declared SQLite type, `NOT NULL` flag, and primary-key flag.
The `events.ref` and `actions.ref` single-column unique constraints and the evidence foreign-key
edges are also required, because fingerprint lookup depends on those durable identities being
unambiguous. Extra columns are not rejected by themselves, but a database claiming schema 9 with a
missing or shape-incompatible required constraint/column fails closed.

## Python WAL, foreign-key, timeout, and migration behavior

The current Python owner behaves differently because it is the schema writer:

1. `Database.__init__` resolves the configured path and creates the parent directory.
2. Every `connect()` uses SQLite timeout `5.0 s`, sets `PRAGMA busy_timeout = 5000`, and enables
   `PRAGMA foreign_keys = ON`; successful contexts commit and exceptional contexts roll back.
3. `init_schema()` is serialized by a process-local lock and calls `_enable_wal()`. WAL enablement is
   retried up to 20 times when SQLite reports a lock, sleeping 50 ms between attempts.
4. Python reads `PRAGMA user_version`, rejects only versions newer than its current version, and then
   performs additive compatibility migrations with `_ensure_column(...)` before executing the full
   idempotent `schema.sql`.
5. During the v7→v8 evidence migration, provenance-bearing historical actions without a digest are
   marked `action-evidence-fingerprint/legacy-unbound/1` without inventing a historical digest.
6. Finally Python sets `PRAGMA user_version = 9`.

Lane C intentionally owns none of those mutation steps. In particular, Rust never changes journal
mode. A read-only WAL database is left to SQLite's normal read-only WAL semantics; if the filesystem
or WAL sidecar state cannot be opened safely, opening fails rather than attempting repair or mode
changes.

## Action evidence payload parity

Python fingerprints the semantic value obtained after decoding persisted JSON, not the literal JSON
text stored in SQLite. The Rust recomputation constructs the same payload fields:

```text
version
├── event
│   ├── ref/source/kind/subject_ref/occurred_at
│   ├── attrs/raw_ref/trace_id/cancel_propagation/received_at
│   └── rule_set_fingerprint/policy_evaluator_version
├── policy_outcome
│   ├── rule_id/outcome/details
│   └── decision_input
└── action
    ├── ref/kind/subject_ref/args/status/result/error
    ├── event_ref/rule_id/action_chain_ref/rule_action_index
    └── execution_provenance
```

The event must exist and there must be exactly one `selected` policy outcome for the action's
`event_ref + rule_id`, matching Python. Unattributed/incomplete evidence returns no recomputed digest;
malformed JSON fails closed.

The digest format is exactly:

```text
action-evidence-fingerprint/1:sha256:<64 lowercase hex characters>
```

The crate also mirrors Python's `valid`, `mismatch`, and `legacy_unavailable` classification for the
current and legacy-unbound fingerprint markers. Recalculation is performed inside one SQLite read
transaction so event/outcome/action evidence comes from one snapshot.

## Canonical JSON compatibility proven in this pass

A custom serializer is used instead of assuming `serde_json::to_string` is byte-identical to CPython.
Fixtures were generated with:

```python
json.dumps(
    value,
    sort_keys=True,
    separators=(',', ':'),
    ensure_ascii=False,
).encode('utf-8')
```

The checked byte-level subset includes:

- recursively sorted object keys, including non-ASCII keys;
- Unicode key ordering across BMP/supplementary-plane boundaries;
- compact `,` and `:` separators with no whitespace;
- UTF-8 non-ASCII strings without ASCII escaping;
- Python-compatible escapes for quotes, backslashes, C0 controls, newline/tab/backspace/formfeed/CR;
- literal U+2028/U+2029, DEL, `/`, and supplementary-plane characters under `ensure_ascii=False`;
- arrays, nested objects, booleans, and null;
- signed `i64` and unsigned `u64` integer values, including `u64::MAX`;
- reordered input object keys producing the same canonical bytes;
- duplicate JSON object member names as accepted by the default Python/Rust decoders, with the last
  member value winning before canonical serialization;
- a complete action-evidence payload containing Unicode, nested structures, booleans/null, arrays,
  execution provenance, policy evidence, and action results.

The Python-generated full action fixture has the expected fingerprint:

```text
action-evidence-fingerprint/1:sha256:40e4a2e37f95ec431eb4f123ae628550ee3d536c531d462aafe0df5bd1bf8ace
```

## Numeric / JSON edge cases intentionally unsupported

Exact parity is **not claimed** for every value that CPython's permissive `json` module can process.
This pass fails closed for:

- all floating-point JSON numbers, including ordinary finite decimals/exponents;
- integers outside the `i64`/`u64` range;
- Python's non-standard `NaN`, `Infinity`, and `-Infinity` forms;
- malformed stored JSON;
- lone UTF-16 surrogate code points (not representable as valid Rust UTF-8 strings).

This limitation is important because Python and Rust number-to-text algorithms can differ even when
they denote the same numeric value. A future parity corpus can widen the accepted domain only after
showing exact canonical bytes across the required float/exponent/big-integer boundary cases.

Consequently, encountering an unsupported number while recomputing evidence is an error, not a
best-effort fingerprint and not a claim that the historical digest is invalid. Malformed persisted
JSON similarly returns an explicit compatibility error; unlike Python's status helper, Rust does not
collapse that condition into the generic `mismatch` classification.

## Ownership of this crate versus the production runtime

This **store compatibility crate** remains read-only and does not own:

- schema creation, migration, `user_version` mutation, or WAL mode changes;
- any INSERT/UPDATE/DELETE or evidence repair/re-signing;
- schedule claims, leases, rate-limit mutation, ingress mutation, plugin-state mutation, or retention;
- action execution, retry, replay authorization, or external side effects.

A separate `crates/runtime` adapter now reuses this crate's compatibility gate before opening the same
schema-v9 file read-write for an explicitly authorized **scheduler-only** cutover. That adapter may
mutate schedules, schedule claims, and the scheduler-backoff plugin-state namespace while holding the
shared scheduler-writer fence. It still does not initialize or migrate the database.

Python remains authoritative for events/actions/evidence during this transitional mode, and Rust
rejects event/action retention until that durability domain is transferred separately. See
`production-scheduler-cutover.md` for the precise ownership and rollback contract. The broader global
writer cutover remains gated on parity/shadow evidence rather than being implied by this scoped
adapter.
