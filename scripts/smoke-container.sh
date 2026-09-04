#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MODE="${1:-minimal}"
case "$MODE" in
  minimal)
    ENV_FILE=".env.example"
    EXTRA_COMPOSE=()
    ;;
  *)
    echo "usage: $0 [minimal]" >&2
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
cleanup() {
  # The smoke service deliberately runs as UID 10001 and creates XDG state
  # beneath the temporary /srv/data bind mount. Rootless Docker cannot chmod
  # those mapped-UID files as container root, so let the service UID remove its
  # own temporary state before the host removes the now-empty fixture tree.
  # Production mounts are never touched: the smoke override binds only $TMP.
  (
    cd "$ROOT/infra"
    "${COMPOSE[@]}" run --rm --no-deps --entrypoint sh "$SERVICE" \
      -c 'rm -rf /srv/run/* /srv/run/.[!.]* /srv/run/..?* /srv/data/* /srv/data/.[!.]* /srv/data/..?*' \
      >/dev/null 2>&1
  ) || true
  (cd "$ROOT/infra" && "${COMPOSE[@]}" down --remove-orphans --volumes >/dev/null 2>&1) || true
  rm -rf "$TMP"
}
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
mkdir -p "$TMP/rules.d"
chmod 0777 "$TMP/rules.d"
cat >> "$TMP/override.yml" <<YAML
      - "$TMP/rules.d:/srv/rules.d"
      - "$ROOT/infra/deploy/call-baxter.yml:/srv/config/call-baxter.yml:ro"
YAML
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
"${COMPOSE[@]}" exec -T "$SERVICE" python -c '
from importlib.metadata import entry_points, version

if version("cb-social-plugin") != version("call-baxter"):
    raise SystemExit("smoke failed: cb-social-plugin version is not coordinated")
available = {item.name for item in entry_points(group="call_baxter.plugins")}
missing = {"bluesky", "mastodon", "x"} - available
if missing:
    raise SystemExit(f"smoke failed: social plugin entry points missing: {sorted(missing)}")
'
uid="$(${COMPOSE[@]} exec -T "$SERVICE" id -u | tr -d '\r')"
if [[ "$uid" == "0" ]]; then
  echo "smoke failed: container is running as root" >&2
  exit 1
fi
echo "$MODE container smoke passed"
