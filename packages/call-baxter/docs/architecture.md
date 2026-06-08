# Architecture

## Runtime model

The runtime is built around four primitives:

- `EventEnvelope`: the normalized fact published into the runtime
- `RuleSpec`: declarative match + actions loaded from YAML
- `ActionInvocation`: a structured action request with optional `on_success` / `on_error` follow-ups
- `ScheduleSpec`: a persisted poller schedule

## Functional division

### Daemon

The daemon owns:

- loading config and plugin modules
- loading YAML rules from `rules.d`
- keeping the SQLite state
- serving HTTP control routes
- running ingress adapters, pollers, and action execution

### CLI

The CLI is a thin operator surface. It can:

- operate locally against the same runtime implementation
- or speak HTTP to the daemon using `--daemon-url`

This keeps the command surface stable while the daemon stays the source of truth when running as a long-lived service.

## Context contracts

Each event definition declares a `yields` context schema.
Each action definition declares an `expects` context schema.

The runtime validates both before persisting or executing work. This provides a low-friction but explicit contract for:

- what a plugin promises to emit
- what an executor requires to run

## Plugins

Plugins are discovered from an explicit list in the YAML config using `importlib.import_module(...)` and a `register(registry)` function.

This start version intentionally avoids depending on entry-point discovery, but leaves room for it later.
