#!/bin/sh
set -eu

ROOT=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
IMAGE=${CALL_BAXTER_HOME_CONTROL_IMAGE:-call-baxter:home-control}
APP_KIT_SOURCE=${TELEGRAM_APP_KIT_SOURCE:-}

if [ -z "$APP_KIT_SOURCE" ] || [ ! -f "$APP_KIT_SOURCE/pyproject.toml" ]; then
  echo "TELEGRAM_APP_KIT_SOURCE must point at the reviewed telegram-app-kit checkout" >&2
  exit 1
fi

WORK_PARENT=${CALL_BAXTER_BUILD_WORKDIR:-${XDG_RUNTIME_DIR:-$ROOT/build/tmp}/call-baxter-home-control-image}
mkdir -p "$WORK_PARENT"
WORKDIR=$(mktemp -d "$WORK_PARENT/build.XXXXXX")
trap 'rm -rf "$WORKDIR"' EXIT HUP INT TERM
mkdir -p "$WORKDIR/tmp" "$WORKDIR/appkit-dist"

APP_KIT_VERSION=$(python - "$APP_KIT_SOURCE/pyproject.toml" <<'PY'
import pathlib
import sys
import tomllib

data = tomllib.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
print(data["project"]["version"])
PY
)

SOURCE_DATE_EPOCH=${TELEGRAM_APP_KIT_SOURCE_DATE_EPOCH:-315532800}
(
  cd "$APP_KIT_SOURCE"
  TMPDIR="$WORKDIR/tmp" SOURCE_DATE_EPOCH="$SOURCE_DATE_EPOCH" \
    python -m build --wheel --outdir "$WORKDIR/appkit-dist"
)

set -- "$WORKDIR"/appkit-dist/telegram_app_kit-*.whl
if [ "$#" -ne 1 ] || [ ! -f "$1" ]; then
  echo "expected exactly one telegram-app-kit wheel" >&2
  exit 1
fi
APP_KIT_WHEEL=$1
APP_KIT_SHA256=$(sha256sum "$APP_KIT_WHEEL" | awk '{print $1}')

BASE_IMAGE="${IMAGE}-base-$$"
docker build \
  --file "$ROOT/infra/Dockerfile" \
  --tag "$BASE_IMAGE" \
  "$ROOT"

docker build \
  --file "$ROOT/infra/Dockerfile.home-control" \
  --build-arg "CALL_BAXTER_BASE_IMAGE=$BASE_IMAGE" \
  --build-arg "TELEGRAM_APP_KIT_VERSION=$APP_KIT_VERSION" \
  --build-arg "TELEGRAM_APP_KIT_SHA256=$APP_KIT_SHA256" \
  --build-context "telegram_app_kit_dist=$WORKDIR/appkit-dist" \
  --tag "$IMAGE" \
  "$ROOT"

docker image rm "$BASE_IMAGE" >/dev/null 2>&1 || true

capability=$(docker image inspect \
  --format '{{ index .Config.Labels "dev.fkr.call-baxter.capability.telegram-edit-message" }}' \
  "$IMAGE")

if [ "$capability" != "1" ]; then
  echo "built image lacks telegram-edit-message capability label" >&2
  exit 1
fi

miniapp_capability=$(docker image inspect \
  --format '{{ index .Config.Labels "dev.fkr.call-baxter.capability.telegram-miniapp-runtime" }}' \
  "$IMAGE")
image_app_kit_version=$(docker image inspect \
  --format '{{ index .Config.Labels "dev.fkr.call-baxter.telegram-app-kit.version" }}' \
  "$IMAGE")
image_app_kit_sha256=$(docker image inspect \
  --format '{{ index .Config.Labels "dev.fkr.call-baxter.telegram-app-kit.sha256" }}' \
  "$IMAGE")

if [ "$miniapp_capability" != "1" ] \
  || [ "$image_app_kit_version" != "$APP_KIT_VERSION" ] \
  || [ "$image_app_kit_sha256" != "$APP_KIT_SHA256" ]; then
  echo "built image lacks the reviewed Telegram Mini App package identity" >&2
  exit 1
fi

docker run --rm --entrypoint python "$IMAGE" -c \
  "import importlib.metadata as m; import telegram_app; from telegram_app import render_miniapp, verify_signed_init_data; assert m.version('telegram-app-kit') == '$APP_KIT_VERSION'"

printf 'Built %s with Telegram in-place editing and Mini App runtime support.\n' "$IMAGE"
printf 'telegram-app-kit version=%s sha256=%s\n' "$APP_KIT_VERSION" "$APP_KIT_SHA256"
