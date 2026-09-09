# Rust Baxter core parity — lane B

## Scope and authority

This lane implements only the pure Rust crate under `crates/core/**` and this document. The current
Python implementation remains behavioral authority, principally:

- `call_baxter.models` for normalized event/rule/policy shapes;
- `call_baxter.rules.ordered_rule_specs` for ordering;
- `call_baxter.runtime_rules.RuleEngine` for match/policy behavior;
- `call_baxter.template` for semantics that are deliberately not approximated in this slice.

The crate has no database writes, subprocess/plugin execution, HTTP server, external I/O, or generic
action retry loop. `IMPLICIT_RETRY_SUPPORTED` is explicitly `false`.

## Semantic marker

`POLICY_EVALUATOR_VERSION` is `policy-evaluator/1`, matching the current Python evaluator marker.
Changing any covered decision semantics requires treating that marker as a compatibility boundary.

## Covered parity

The first vertical slice covers:

1. Serde models for `EventEnvelope`, `MatchSpec`, `RateLimitSpec`, `RuleSpec`, and
   `RulePolicyOutcome`, plus the action invocation shape needed to normalize rules.
2. A deliberately narrow `ActionPlan`/`SelectedRulePlan` seam that records only selected top-level
   action kind and rule action index. It does not claim execution semantics.
3. Deterministic ordering: descending numeric priority, then lexical rule ID.
4. Matching:
   - disabled rules never match;
   - source is exact when specified;
   - event kind uses an owned Python-compatible fnmatch implementation rather than a Rust glob
     library;
   - `*` and `?` cross dots (and `/`) like POSIX Python `fnmatch`;
   - bracket sets, negated sets, and ranges are covered by tests;
   - `match.attrs` is shallow equality only. Nested values are compared as complete JSON values;
   - Python's `event.attrs.get(key)` detail is preserved: a missing shallow key compares equal to an
     expected JSON null.
5. Conflict groups:
   - the first matching rule in canonical order becomes the winner;
   - later matching group members yield `conflict_skipped` with winner evidence;
   - winner ownership is taken before rate-limit evaluation, so a rate-limited/missing-key/invalid-key
     winner still suppresses lower-priority peers.
6. Fixed-window rate-limit inspection against a supplied immutable snapshot:
   - dotted `key_attr` traversal is recursive only for the limiter key lookup;
   - canonical scalar keys are `int:<decimal>` and non-empty `str:<value>`;
   - bool, null, empty string, float, array, and object values are invalid;
   - absent/non-object dotted paths yield `rate_limit_key_missing`;
   - invalid present values yield `rate_limit_key_invalid` with Python-style value type names;
   - the window is epoch-aligned exactly like Python (`epoch // window_seconds * window_seconds`);
   - a stale/missing snapshot row starts at count 0 and an allowed inspection reports count 1;
   - a current row at the limit is denied without incrementing the reported count;
   - decision evidence includes Python-compatible key, count, limit, window start, and window seconds.
7. `cancel_propagation`: evaluation stops after the first yielded outcome, including conflict skips,
   limiter denial, and missing/invalid limiter-key outcomes, not only after successful selection.

## Fnmatch compatibility boundary

Python `fnmatch` is platform-normalized via `os.path.normcase`. Rust Baxter is targeting the POSIX
runtime used by Call Baxter, where matching is case-sensitive. The crate therefore owns a
case-sensitive matcher and tests the constructs the current rule engine relies on instead of assuming
another glob crate is equivalent.

The tests cover `*`, `?`, positive/negated bracket classes, ranges, literal unmatched `[`, dotted event
kinds, and the Python behavior that wildcards are not path-separator-aware.

## Intentionally pending / fail-closed seams

The following semantics are intentionally not implemented in this slice:

- rule-variable dependency ordering, recursive-reference rejection, and strict rendering;
- template rendering of event/variable/result expressions;
- recursive `on_success` / `on_error` action chains;
- sequential versus parallel action execution and `stop_on_error` behavior;
- action executor contracts, durable idempotency identities, replay eligibility, and side effects;
- rule-set canonical JSON fingerprinting and historical policy replay;
- Python/YAML/Pydantic's complete input-coercion and validation surface.

A matched rule with non-empty `variables` fails closed with `PolicyError::VariablesPending`; the Rust
core does not silently skip variable rendering or substitute a partial implementation. Action plans
identify selected top-level actions only and make no claim that their arguments or follow-up chains
have been rendered/executed.

`EventEnvelope.occurred_at` is represented as its normalized string because this pure policy slice does
not consume occurrence time. Fixed-window policy time parsing accepts the normalized ISO forms emitted
by the current runtime (`YYYY-MM-DDTHH:MM:SS[.fraction][Z|±HH:MM]`, with naive values interpreted as
UTC as Python does in the DB window helper). Broader `datetime.fromisoformat` syntax remains outside
this slice.

## Verification

Run from the repository root:

```text
cargo fmt --check --manifest-path services/rust-baxter/crates/core/Cargo.toml
cargo test --manifest-path services/rust-baxter/crates/core/Cargo.toml
cargo clippy --manifest-path services/rust-baxter/crates/core/Cargo.toml --all-targets -- -D warnings
```

These checks exercise only the core crate entrypoint. Integration with sibling lanes must not be
repaired by editing their files or the root workspace manifest from this lane.
