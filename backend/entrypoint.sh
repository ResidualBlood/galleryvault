#!/bin/sh
set -e

TARGET_UID="${PUID:-0}"
case "$TARGET_UID" in
    ''|*[!0-9]*)
        echo "[WARN] Invalid PUID '${TARGET_UID}'; falling back to root (0)." >&2
        TARGET_UID=0
        ;;
esac

TARGET_GID="${PGID:-$TARGET_UID}"
case "$TARGET_GID" in
    ''|*[!0-9]*)
        echo "[WARN] Invalid PGID '${TARGET_GID}'; falling back to UID (${TARGET_UID})." >&2
        TARGET_GID="$TARGET_UID"
        ;;
esac

DEFAULT_CMD="uvicorn galleryvault.app.main:app --host 0.0.0.0 --port 8001 --proxy-headers --forwarded-allow-ips=172.16.0.0/12,127.0.0.1"

if [ "$TARGET_UID" = "0" ]; then
    export HOME=/root
    mkdir -p /downloads /gv-cache/logs 2>/dev/null || true
    alembic upgrade head
    if [ $# -gt 0 ]; then
        exec "$@"
    else
        exec $DEFAULT_CMD
    fi
fi

if [ "$(id -u)" = "0" ]; then
    export HOME=/home/app

    groupmod -o -g "$TARGET_GID" app 2>/dev/null || groupadd -o -g "$TARGET_GID" app 2>/dev/null || true
    usermod -o -u "$TARGET_UID" -g "$TARGET_GID" -d /home/app app 2>/dev/null || useradd -o -u "$TARGET_UID" -g "$TARGET_GID" -d /home/app -m app 2>/dev/null || true

    mkdir -p /home/app /downloads /gv-cache/logs 2>/dev/null || true
    chown "$TARGET_UID:$TARGET_GID" /home/app /downloads 2>/dev/null || true
    chown -R "$TARGET_UID:$TARGET_GID" /gv-cache/logs 2>/dev/null || true

    MARKER="/gv-cache/.gv-ownership-${TARGET_UID}-${TARGET_GID}"
    if [ ! -f "$MARKER" ]; then
        chown -R "$TARGET_UID:$TARGET_GID" /gv-cache 2>/dev/null || true
        touch "$MARKER" 2>/dev/null || true
        chown "$TARGET_UID:$TARGET_GID" "$MARKER" 2>/dev/null || true
        chmod 644 "$MARKER" 2>/dev/null || true
    fi

    exec setpriv --reuid="$TARGET_UID" --regid="$TARGET_GID" --init-groups "$0" "$@"
fi

export HOME=/home/app
alembic upgrade head
if [ $# -gt 0 ]; then
    exec "$@"
else
    exec $DEFAULT_CMD
fi
