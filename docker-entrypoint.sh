#!/bin/sh
# 1. Decide where the database lives.
# 2. Starting as root only long enough to make that folder writable, then run the app as the "twiggy" user.
set -e

VOLUME_DIR="${TWIGGY_VOLUME_DIR:-/data}"

# Where is the database?
#  - TWIGGY_DB set          -> use exactly that.
#  - a /data volume exists  -> /data/twiggy.db (Railway, Fly... with a mounted disk): survives restarts.
#  - no /data folder        -> /tmp/twiggy.db (Render free tier, no disk): works, but is erased on every restart.
if [ -z "${TWIGGY_DB:-}" ]; then
  if [ -d "$VOLUME_DIR" ]; then
    TWIGGY_DB="$VOLUME_DIR/twiggy.db"
  else
    TWIGGY_DB="/tmp/twiggy.db"
    echo "note: no $VOLUME_DIR volume found, so the database is $TWIGGY_DB." >&2
    echo "note: this disk is ephemeral: users, orders and tokens are lost whenever the service restarts." >&2
  fi
fi
export TWIGGY_DB

# The folder part of the path, using the shell's own string handling (no external "dirname").
DIR="${TWIGGY_DB%/*}"
if [ "$DIR" = "$TWIGGY_DB" ]; then DIR="."; fi     # a bare file name such as twiggy.db
if [ -z "$DIR" ]; then DIR="/"; fi                  # a file directly under the root, such as /twiggy.db

if [ "$(id -u)" = "0" ]; then
  case "$DIR" in
    /|/tmp|/var/tmp)
      ;;   # shared folders everyone can write to: nothing to fix, and we must never take ownership of them
    *)
      # A freshly mounted volume belongs to root. Give the app user the folder and any existing database files.
      mkdir -p "$DIR"
      chown twiggy:twiggy "$DIR" || echo "warning: could not change ownership of $DIR" >&2
      for f in "$TWIGGY_DB" "$TWIGGY_DB-wal" "$TWIGGY_DB-shm"; do
        if [ -e "$f" ]; then chown twiggy:twiggy "$f" || true; fi
      done
      ;;
  esac
  if command -v setpriv >/dev/null 2>&1; then
    exec setpriv --reuid=twiggy --regid=twiggy --init-groups "$@"
  fi
  echo "warning: setpriv not found, running as root" >&2
fi

exec "$@"
