#!/bin/sh
set -eu

config="${CB_CONFIG_FILE:-/srv/config/call-baxter.yml}"
database="${CB_DATABASE_URL:-/srv/data/cb.db}"
daemon_url="${CB_DAEMON_URL:-http+unix:///srv/run/cb.sock}"

exec /usr/local/bin/call-baxter \
  --config-file "$config" \
  --database-url "$database" \
  --daemon-url "$daemon_url" \
  "$@"
