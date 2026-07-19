#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MODE="${1:-minimal}"
case "$MODE" in
  minimal)
    ENV_FILE=".env.example"
    EXTRA_COMPOSE=()
    ;;
  home-control)
    ENV_FILE=".env.home-control.example"
    EXTRA_COMPOSE=(-f docker-compose.home-control.yml)
    ;;
  *)
    echo "usage: $0 [minimal|home-control]" >&2
    exit 2
    ;;
esac

PROJECT="call-baxter-smoke-${MODE}-${USER:-user}"
SERVICE="call-baxter"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/cb-smoke.XXXXXX")"
COMPOSE=(
  docker compose
  --env-file "$ENV_FILE"
  --project-name "$PROJECT"
  -f docker-compose.yml
  "${EXTRA_COMPOSE[@]}"
  -f "$TMP/override.yml"
)
cleanup(){ (cd "$ROOT/infra" && "${COMPOSE[@]}" down --remove-orphans --volumes >/dev/null 2>&1) || true; rm -rf "$TMP"; }
trap cleanup EXIT
mkdir -p "$TMP/run" "$TMP/data"
chmod 0777 "$TMP/run" "$TMP/data"
cat > "$TMP/override.yml" <<YAML
services:
  call-baxter:
    volumes:
      - "$TMP/run:/srv/run"
      - "$TMP/data:/srv/data"
YAML
if [[ "$MODE" == "minimal" ]]; then
  mkdir -p "$TMP/rules.d"
  chmod 0777 "$TMP/rules.d"
  cat >> "$TMP/override.yml" <<YAML
      - "$TMP/rules.d:/srv/rules.d"
      - "$ROOT/infra/deploy/call-baxter.yml:/srv/config/call-baxter.yml:ro"
YAML
fi
cd "$ROOT/infra"
"${COMPOSE[@]}" config --quiet
"${COMPOSE[@]}" build "$SERVICE"
"${COMPOSE[@]}" up -d "$SERVICE"
cid="$(${COMPOSE[@]} ps -q "$SERVICE")"
if [[ -z "$cid" ]]; then
  echo "smoke failed: container id not found" >&2
  exit 1
fi
for _ in $(seq 1 60); do
  if "${COMPOSE[@]}" exec -T "$SERVICE" test -S /srv/run/cb.sock >/dev/null 2>&1; then
    break
  fi
  sleep 1
done
"${COMPOSE[@]}" exec -T "$SERVICE" call-baxter --config-file /srv/config/call-baxter.yml --daemon-url http+unix:///srv/run/cb.sock health >/dev/null
if [[ "$MODE" == "home-control" ]]; then
  "${COMPOSE[@]}" exec -T "$SERVICE" \
    call-baxter --config-file /srv/config/call-baxter.yml \
    --daemon-url http+unix:///srv/run/cb.sock plugins list | grep -q 'home_control'
  "${COMPOSE[@]}" exec -T "$SERVICE" \
    call-baxter --config-file /srv/config/call-baxter.yml \
    --daemon-url http+unix:///srv/run/cb.sock rules list | grep -q 'home-control-message'
fi
uid="$(${COMPOSE[@]} exec -T "$SERVICE" id -u | tr -d '\r')"
if [[ "$uid" == "0" ]]; then
  echo "smoke failed: container is running as root" >&2
  exit 1
fi
echo "$MODE container smoke passed"
