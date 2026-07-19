# CLI surface

All commands require `--config-file`.
Use `--daemon-url http://127.0.0.1:8943` to target a running daemon.
Without `--daemon-url`, the CLI runs the runtime locally against the configured database.
Use `http+unix:///absolute/path/to/cb.sock` for a Unix-domain socket. If daemon admin
authentication is enabled, set `CALL_BAXTER_API_KEY` or pass `--daemon-api-key`.

## Health and reload

```text
cb --config-file <file> health
cb --config-file <file> reload
```

Remote CLI calls raise on HTTP 4xx/5xx responses. `health` exits non-zero unless the
daemon returns `"ok": true`, which makes it safe for Docker and service-manager checks.

## Plugins and rules

```text
cb --config-file <file> plugins list
cb --config-file <file> rules list
```

## Context contracts

```text
cb --config-file <file> context event list
cb --config-file <file> context event show <kind>
cb --config-file <file> context action list
cb --config-file <file> context action show <kind>
```

These commands are the operator-facing way to inspect what events yield and what actions expect.

## Events

```text
cb --config-file <file> events list [--kind KIND]
cb --config-file <file> events publish --kind KIND --source SOURCE --attrs-file payload.json [--subject-ref REF] [--occurred-at ISO]
```

`--attrs-file` must be a JSON object file.

## Actions

```text
cb --config-file <file> actions list [--kind KIND]
cb --config-file <file> actions execute --kind KIND --args-file payload.json [--subject-ref REF]
```

`--args-file` must be a JSON object file.

## Ingress adapters

```text
cb --config-file <file> ingress list
cb --config-file <file> ingress run --name NAME --payload-file payload.json
```

Ingress adapters are the hook point for source-specific webhook or polling payloads.
They normalize source-native payloads into internal `EventEnvelope` instances.

## Pollers

```text
cb --config-file <file> pollers list
cb --config-file <file> pollers run --name NAME [--config-file payload.json]
```

## Schedules

```text
cb --config-file <file> schedules list
cb --config-file <file> schedules sync
cb --config-file <file> schedules run-due
```

Schedules are currently sourced from the YAML config and mirrored into SQLite.
