# Architecture

## Core stance

The local SQLite projection and CLI are the core of this package.

The optional daemon is still present for testing or local HTTP workflows, but it is no longer required in the preferred `call-baxter` integration model. In that model, Telegram updates can enter through `call-baxter`, and `tg-agent-cli` is used as the projection/index layer only.

## Layers

```text
api/
  Telegram Bot API adapter and generated Telegram request/response models

ingest/
  update normalization, media extraction, and persistence policy

store/
  SQLite schema and small DB helpers

services/
  query services, outbound action services, polling service, hook registry

cli/
  pydantic-settings command tree

daemon/
  FastAPI application exposing the same service operations over HTTP
```

## Division between CLI and daemon

### CLI

The CLI is optimized for:

- local inspection of already ingested state
- shell automation
- ref-based outbound actions
- manual polling or schedule management
- reproducible examples of modern `pydantic-settings` CLI composition

### daemon

The daemon remains useful for:

- local debugging of projection services over HTTP
- temporary integration before `call-baxter` is introduced
- service-style deployments that still want an HTTP wrapper around the projection DB

But the package no longer requires a daemon to stay useful.

## Polling model

Polling is represented explicitly instead of being hidden in a worker script.

```text
tg_poll_schedules
  desired cadence and filters

tg_poll_runs
  execution evidence

PollingService
  live getUpdates call + normalization + hook emission
```

The scheduler model is intentionally simple:

- schedules have `interval_seconds`, `timeout_seconds`, `limit`, `allowed_updates`, `hook_names`, and `source`
- `run_due_schedules()` is the primitive loop
- external supervisors can call that periodically

This keeps the backend fixed and testable while leaving deployment policy outside the core library.

## Media policy

Media persistence is normalized into `tg_message_media` and controlled by `MediaPolicy`.

```text
storage_mode = skip
  metadata only

storage_mode = file
  bytes written under media base dir; DB links to local_path

storage_mode = blob
  bytes stored in SQLite BLOB column
```

Default scaffold policy is `file`, because it keeps the DB browse-friendly while avoiding unbounded database growth for larger assets.

## Hooking point

The scaffold does not ship a full callback DSL yet. Instead it offers a smaller extension point:

```text
HookRegistry.register(name, callable)
PollingService(..., hook_registry=registry)
```

That gives later services a stable place to subscribe to polled update batches without entangling the core browse model with arbitrary callback semantics.
