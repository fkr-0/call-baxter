# call-baxter monorepo

Monorepo layout:

- `packages/call-baxter`:
  - generic callback/runtime scaffold
  - webhook ingress, pollers, schedules, rules, and actions
  - Telegram integrated as a plugin
- `packages/tg-agent-cli`:
  - Telegram projection/index database and CLI
  - browse chats, messages, callbacks, media, and action history from `tg.db`
- `packages/wordpress-plugin`:
  - WordPress bridge plugin for mirroring Telegram events into WordPress posts
  - idempotent media upload, hashtag routing, and gallery support
- `infra`:
  - Docker/Compose and Caddy deployment assets
- `rules.d`:
  - operator rule files
- `services/rust-baxter`:
  - Rust service/docs kept in the same repository

## Runtime split

```text
Telegram webhook or poll
  -> call-baxter telegram plugin
  -> persist into tg-agent-cli projection db
  -> emit telegram.* events
  -> call-baxter rules/actions
  -> tg-agent-cli operates directly on tg.db for browse/operator commands
```

## Deploy from monorepo root

```bash
cd infra
cp .env.example .env
docker compose up --build
```
