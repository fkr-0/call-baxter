# Rust Baxter external plugin protocol v1

This document specifies the first fail-closed subprocess boundary for Rust Baxter. It is deliberately
limited to protocol models and framing. Process spawning, process-group supervision, restart policy,
environment allowlisting, and durable runtime recovery belong to later crates.

## Transport and framing

- stdin: host-to-helper protocol frames only.
- stdout: helper-to-host protocol frames only.
- stderr: helper logs only; stderr is never parsed as protocol data.
- encoding: UTF-8 JSON Lines, exactly one JSON object followed by LF per frame.
- protocol version: `1`.
- capability-manifest version: `1`.
- unknown JSON fields are rejected on protocol-owned structures.
- malformed JSON, missing LF, empty frames, and oversized frames are rejected.

Every stdin frame is a `HostMessage` and every stdout frame is a `HelperMessage`. Both are tagged by
`message_type`, so requests, responses, handshake messages, lifecycle transitions, cancellation, and
shutdown are unambiguous without trial-deserializing multiple shapes.

Default limits are defined in `plugin-protocol` and are part of the handshake:

| Limit | Default |
| --- | ---: |
| maximum JSON payload | 1 MiB |
| maximum in-flight requests | 32 |
| maximum pending responses | 64 |
| backpressure policy | `reject_before_write` |

The host must not create an unbounded stdin queue. When admission reaches the negotiated in-flight or
pending-response bound, it stops admitting work before writing another request. The helper's declared
concurrency can be lower than the host limit and is also authoritative.

## Capability manifest

A helper advertises three independent capability sets:

- ingress helpers: input schema version and yielded event schema version;
- pollers: input/event schema versions plus optional cursor schema version;
- actions: argument/result schema versions plus an execution contract and optional non-secret
  authorization identity.

`HelperHello` carries a lowercase 64-character SHA-256 digest of the advertised manifest payload.
Keeping the digest outside the payload avoids a self-referential hash. Every ordinary request and
response pins the accepted digest so a helper cannot silently change capability semantics underneath
in-flight work. The runtime is responsible for computing and persisting the canonical manifest
digest; this crate only validates the digest shape.

Action execution contracts preserve the current Python `ActionExecutionContract` vocabulary:

- replay safety: `pure_read_only`, `locally_idempotent`, `externally_idempotent`,
  `non_idempotent`, `unknown`;
- side-effect scope: `none`, `local`, `external`, `unknown`;
- authorization scope: `selected_rule_policy`, `runtime_local`, `runtime_external`, `unknown`;
- idempotency class, serialized under the Python-compatible field name `idempotency`:
  `not_required`, `local_durable_key`, `external_durable_key`, `unsupported`, `unknown`;
- retry safety: `safe`, `unsafe`, `unknown`.

The contract version is exactly `action-executor-contract/1`. Authorization identity, when present,
uses `action-executor-authorization-identity/1` and contains only a stable provider and subject. It
must not contain a token, password, private key, bearer credential, or other secret.

## Request identity, deadlines, and action mutation identity

Every request envelope contains:

- `protocol_version`;
- unique `request_id`;
- durable `correlation_id`;
- the pinned `manifest_digest`;
- optional absolute `deadline_unix_ms`;
- one typed ingress, poller, or action payload.

Every action request additionally contains a required `mutation_id`. This is the durable recovery
identity for one intended side effect and exists even when the external provider has no idempotency
mechanism. `idempotency_key` is optional and is only populated when the selected action contract and
provider support a durable idempotency key.

A `mutation_id` is not permission to retry. It is evidence used to reconcile an uncertain attempt.

## Success and failure

Successful action responses can report only:

- `no_mutation`; or
- `confirmed`, optionally with a non-secret external reference.

There is intentionally no successful `ambiguous` state.

Protocol error classes are:

| Class | Meaning |
| --- | --- |
| `invalid_request` | structurally or semantically invalid request |
| `unsupported_protocol` | protocol version is not supported |
| `unsupported_capability` | pinned manifest does not provide the requested capability |
| `executor_failure` | helper execution failed with a non-ambiguous delivery state |
| `deadline_exceeded` | deadline elapsed before a safe completion |
| `cancelled` | cancellation was honored before an ambiguous mutation state |
| `recovery_required` | external delivery is ambiguous and must be reconciled |
| `helper_unavailable` | helper cannot accept or complete work safely |

Delivery state is explicit on errors: `not_applicable`, `not_attempted`, `known_not_delivered`,
`confirmed`, or `ambiguous`. The protocol rejects an `ambiguous` delivery state unless the error class
is `recovery_required`, and a `recovery_required` error must contain both `recovery_id` and
`mutation_id`.

This is the fail-closed boundary: an executor crash, EOF, timeout, cancellation, or transport loss
after an external mutation may have started must become `recovery_required` when delivery cannot be
proven. It must not be rewritten into `executor_failure`, `cancelled`, or `helper_unavailable` merely
to make it retryable.

## Handshake and lifecycle

The directional `HostMessage` / `HelperMessage` wire types define this startup sequence:

1. helper emits `HelperHello`, including request/correlation identity, helper instance identity, the
   complete capability manifest, and its separately carried digest;
2. host validates protocol version, manifest version/digest and local policy, then returns `HostHello`
   with the accepted digest and negotiated limits;
3. helper emits lifecycle `ready` before ordinary requests may be admitted;
4. helper may transition to `draining`, which rejects new requests while bounded in-flight requests
   finish;
5. helper may transition to `unavailable`, which rejects new work and supplies an optional reason.

The lifecycle state is helper-instance-scoped so a restarted process cannot be confused with its
predecessor. EOF before or after readiness makes that helper instance unavailable. The later runtime
supervisor must decide how to restart it; this crate does not spawn or kill processes.

`CancelEnvelope` and `ShutdownEnvelope` are versioned control requests with request and correlation
identity. Cancellation is cooperative. If cancellation races with an external mutation and delivery
becomes uncertain, the response is `recovery_required`, not `cancelled`.

## Retry and recovery rule

There is no generic retry API or retry loop in this crate.

A later runtime may consider replay only from durable evidence that includes the selected action
execution contract, authorization identity, idempotency evidence, policy provenance, and action
lineage. `retry_safety = safe` alone is not sufficient authority to replay an external mutation.
Unknown, non-idempotent, changed, or ambiguously delivered actions remain fail-closed until an
explicit recovery path resolves them.

## Deliberately deferred decisions

The following are not silently fixed by protocol v1 and require later integration decisions:

- the canonical byte algorithm used to calculate `manifest_digest`;
- exact event/action schema registries behind the schema-version strings;
- durable mapping from `mutation_id` / `recovery_id` into Rust Baxter storage;
- process-group supervision, restart budgets, environment allowlists, and hard-kill behavior;
- whether helpers may use bounded multiplexing in production or are initially forced to serial mode.
