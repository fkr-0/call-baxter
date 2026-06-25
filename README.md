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

## Quickstart from monorepo root

Run the canonical verification gate before changing or releasing the repository:

```bash
./scripts/verify.sh
```

This root gate runs all package tests, ruff, mypy, package builds, Compose validation, Docker hardening checks, infra todo checks, repository hygiene checks, documentation command checks, quality/architecture todo checks, and coverage floors.

Focused infra todo verification is also available with:

```bash
./scripts/verify-infra-todos.sh
```

Focused quality/architecture todo verification is available with:

```bash
./scripts/verify-qual-arch-todos.sh
```

## Deploy from monorepo root

```bash
cd infra
cp .env.example .env
docker compose up --build
```

## Documentation

The repository includes a root `mkdocs.yml` configured for Material for MkDocs. The site is built from `docs/` wrapper pages that include the package-local markdown, so the package docs remain the canonical source.

Local preview:

```bash
uvx --with mkdocs-material mkdocs serve
```

## Automation

- `.github/workflows/ci.yml` runs package tests, linting, type checks, package builds, docs build, and the existing full `scripts/verify.sh` gate.
- `.github/workflows/docs.yml` deploys the MkDocs site to GitHub Pages from `main` or `master`.
- `.github/workflows/release.yml` builds wheel and sdist artifacts for all Python packages on tags matching `v*` and attaches them to a GitHub release.

## Docker deployment

The repo now has two container deployment layouts:

- `infra/` keeps the original minimal runtime + Caddy deployment assets.
- `docker/` is a self-contained env-file driven bundle with `call-baxter`, `caddy`, `mariadb`, and `wordpress`, plus mounted config and rules for the Telegram-to-WordPress flow.
