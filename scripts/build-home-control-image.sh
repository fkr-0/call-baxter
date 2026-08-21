#!/bin/sh
set -eu

ROOT=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
IMAGE=${CALL_BAXTER_HOME_CONTROL_IMAGE:-call-baxter:home-control}

docker build \
  --file "$ROOT/infra/Dockerfile" \
  --tag "$IMAGE" \
  "$ROOT"

capability=$(docker image inspect \
  --format '{{ index .Config.Labels "dev.fkr.call-baxter.capability.telegram-edit-message" }}' \
  "$IMAGE")

if [ "$capability" != "1" ]; then
  echo "built image lacks telegram-edit-message capability label" >&2
  exit 1
fi

printf 'Built %s with Telegram in-place editing support.\n' "$IMAGE"
