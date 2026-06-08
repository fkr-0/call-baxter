# call-baxter

A generic callback/runtime scaffold with:

- a daemon exposing a stable HTTP control plane
- a CLI built with `pydantic-settings` subcommands
- explicit plugin loading from config
- YAML rules as operator-friendly source of truth
- SQLite persistence for events, actions, and poll schedules
- typed context contracts for event yields and action expects
- a Telegram plugin that uses the same event-production pipeline for webhook ingress and polling

## Quick start

```bash
python -m venv .venv
. .venv/bin/activate
pip install -e .[dev]

call-baxter --config-file examples/config.yml health
call-baxter --config-file examples/config.yml plugins list
call-baxter --config-file examples/config.yml context event show telegram.message.new
call-baxter --config-file examples/config.yml ingress run --name telegram.update --payload-file examples/telegram-update.json
call-baxter --config-file examples/config.yml events list
```

Run the daemon over TCP for local development:

```bash
call-baxterd --config-file examples/config.yml --port 8943
call-baxter --config-file examples/config.yml --daemon-url http://127.0.0.1:8943 health
```

Run the daemon over a Unix socket for deployment:

```bash
call-baxterd --config-file ../../infra/deploy/call-baxter.yml --database-url ../../infra/data/cb.db --uds ../../infra/run/cb.sock
```

## What this scaffold proves

- The common ground is a normalized event envelope, not a Telegram-shaped payload.
- Plugins contribute event definitions, action definitions, pollers, and ingress adapters.
- Rules are loaded from YAML, matched against events, and trigger actions.
- Schedules are synced from config and can run due pollers.
- Telegram can be folded into this runtime for event-driven automations while still keeping a separate Telegram projection/index in `tg-agent-cli`.

See the docs folder for architecture, CLI semantics, schema, daemon API, Telegram notes, interop notes, and deployment guidance.
