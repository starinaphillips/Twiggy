#!/bin/sh
# Starts as root only long enough to make the database folder writable (a freshly mounted volume is
# owned by root), then runs the app as the unprivileged "twiggy" user. If already unprivileged, just runs it.
set -e

DB="${TWIGGY_DB:-/data/twiggy.db}"
DIR="$(dirname "$DB")"

if [ "$(id -u)" = "0" ]; then
  mkdir -p "$DIR"
  chown -R twiggy:twiggy "$DIR" || echo "warning: could not change ownership of $DIR"
  if command -v setpriv >/dev/null 2>&1; then
    exec setpriv --reuid=twiggy --regid=twiggy --init-groups "$@"
  fi
  echo "warning: setpriv not found, running as root"
fi

exec "$@"
