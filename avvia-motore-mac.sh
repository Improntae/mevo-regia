#!/bin/bash
# Avvia Mevo Regia come MOTORE (usato dal servizio launchd e dall'avvio manuale).
cd "$(dirname "$0")" || exit 1
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
xattr -dr com.apple.quarantine . 2>/dev/null
chmod +x bin/mediamtx-darwin-*/mediamtx 2>/dev/null
PY="$(command -v python3 || echo /usr/bin/python3)"
exec "$PY" server.py --motore "$@"
