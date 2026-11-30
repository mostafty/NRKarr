#!/bin/sh
# Runs as root only long enough to prepare the mounted folders, then starts the app as PUID:PGID,
# so files in your library belong to your own user instead of root.
set -e
PUID="${PUID:-1000}"
PGID="${PGID:-1000}"
mkdir -p /data /media/Shows /media/Movies /media/.staging
if [ "$(id -u)" = "0" ]; then
  chown "$PUID:$PGID" /data /media/Shows /media/Movies /media/.staging 2>/dev/null || true
  chown -R "$PUID:$PGID" /data 2>/dev/null || true
  exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups "$@"
fi
exec "$@"
