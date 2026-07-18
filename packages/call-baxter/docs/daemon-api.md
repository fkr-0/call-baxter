# Daemon HTTP API

## Health and reload

- `GET /v1/health`
- `POST /v1/reload`

`POST /v1/reload` rereads the original YAML configuration file. It validates plugins and the complete rule set, reconciles schedules transactionally, disables removed schedules, and only then swaps the live runtime state. Invalid or duplicate rules return an error and leave the current runtime active.

## Registry and rule inspection

- `GET /v1/plugins`
- `GET /v1/rules`
- `GET /v1/context/events`
- `GET /v1/context/actions`

## Events and actions

- `GET /v1/events`
- `POST /v1/events/publish`
- `GET /v1/actions`
- `POST /v1/actions/execute`

## Ingress and pollers

- `GET /v1/ingress`
- `POST /v1/ingress/{name}`
- `GET /v1/pollers`
- `POST /v1/pollers/{name}/run`

## Schedules

- `GET /v1/schedules`
- `POST /v1/schedules/sync`
- `POST /v1/schedules/run-due`

Schedule execution is protected by SQLite leases, so a manual `run-due` request cannot race the daemon background loop or another replica into executing the same due schedule twice.
