# rust-baxter architecture sketch

## Scope

Rewrite only the always-on runtime core from `call-baxter` into Rust.

Keep source-specific API integrations, rich projection stores, and fast-moving adapters outside the Rust process until the protocol is very stable.

## Suggested ownership

### Rust core

- event log storage
- rule loading and validation
- matcher engine
- schedule evaluation
- action graph orchestration
- daemon HTTP control plane
- durable execution records

### External plugins

- Telegram normalization and projection persistence
- CalDAV pollers and diffing logic
- email adapters
- domain-specific match helpers if needed later

## Protocol recommendation

Use a structured external-process protocol first:

- newline-delimited JSON over stdin/stdout
- versioned request and response envelopes
- manifest handshake for capabilities
- explicit context schemas for yielded events and expected action args

This keeps the Rust daemon small and memory-efficient while preserving inter-language operability.
