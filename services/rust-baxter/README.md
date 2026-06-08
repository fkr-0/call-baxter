# rust-baxter

`rust-baxter` is the codename for a future Rust rewrite of the `call-baxter` core only.

## Proposed split

- Rust owns:
  - event log
  - rule loading and compilation
  - matcher engine
  - scheduler / poll orchestration
  - action execution graph and retries
  - daemon HTTP control plane
- External plugins own:
  - source-specific API clients
  - projection stores such as `tg-agent-cli`
  - rich pollers and actions implemented in Python or other languages

## Recommended plugin protocol

Use a structured external-process plugin contract instead of dynamic in-process FFI first.

### Process model

- `rust-baxter` launches plugin helpers as subprocesses.
- It sends JSON Lines requests on stdin.
- It receives JSON Lines responses on stdout.
- stderr is reserved for logs.

### Capability manifest

Each plugin exposes a manifest describing:

- provided ingress adapters
- provided pollers
- provided actions
- yielded event context
- expected action context

### Why this shape

- keeps the always-on daemon small and memory-efficient
- keeps plugin boundaries language-neutral
- allows Python-heavy integrations such as Telegram and CalDAV to evolve independently
- avoids forcing shell strings to become the canonical automation model

## Telegram in a rust-baxter future

Telegram remains a plugin plus projection store:

- incoming webhook or poll result enters `rust-baxter`
- Telegram plugin normalizes `telegram.*` events
- plugin persists projection state into `tg.db`
- `tg-agent-cli` continues to browse and operate on that projection store directly

This preserves the current clean split while moving only the always-on runtime core into Rust.
