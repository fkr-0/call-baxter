#!/bin/sh
set -eu

mkdir -p \
  /srv/run \
  /srv/data \
  /srv/rules.d \
  /srv/data/tg-media \
  /srv/config \
  "${HOME:-/srv/data/home}" \
  "${XDG_CONFIG_HOME:-/srv/data/xdg/config}" \
  "${XDG_DATA_HOME:-/srv/data/xdg/data}" \
  "${XDG_CACHE_HOME:-/srv/data/xdg/cache}" \
  "${XDG_STATE_HOME:-/srv/data/xdg/state}"
rm -f /srv/run/cb.sock

exec call-baxterd "$@"
