# E2E Corpus

Each `*.json` file defines one replay scenario for call-baxter correctness checks.

## Schema

```json
{
  "name": "scenario name",
  "description": "optional notes",
  "config": {
    "telegram": {
      "enabled": true
    }
  },
  "steps": [
    {
      "kind": "ingress",
      "name": "telegram.update",
      "payload": {}
    }
  ],
  "assertions": {
    "event_kinds_present": ["telegram.message.new"],
    "projection_min_counts": {
      "messages": 1,
      "callbacks": 0,
      "media": 0
    },
    "idempotency": {
      "repeat_step_indexes": [0],
      "stable_projection_counts": true
    }
  }
}
```

## Notes

- `steps.kind` supports:
  - `ingress`: calls `runtime.run_ingress(name, payload)`
  - `poller`: calls `runtime.run_poller(name, payload or {})`
- `idempotency.repeat_step_indexes` replays selected steps once more after the first pass.
- Add sanitized real Telegram payloads here as new files.
