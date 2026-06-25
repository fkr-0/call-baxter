#!/bin/sh
set -eu

mkdir -p /srv/run /srv/data /srv/rules.d /srv/data/tg-media /srv/config
rm -f /srv/run/cb.sock

exec call-baxterd "$@"
