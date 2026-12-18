#!/bin/bash
# Mevo Regia - avvio su macOS.
# Doppio clic su questo file, oppure da Terminale:  bash avvia-mac.command
cd "$(dirname "$0")" || exit 1

echo "Mevo Regia - preparazione..."

# File scaricati da Internet o via AirDrop: macOS li blocca finche' non togliamo la quarantena.
xattr -dr com.apple.quarantine . 2>/dev/null
chmod +x bin/mediamtx-darwin-*/mediamtx 2>/dev/null

# Python 3 (incluso negli Strumenti da riga di comando di Xcode).
PY=""
for c in python3 /usr/bin/python3 /opt/homebrew/bin/python3 /usr/local/bin/python3; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null; then
    PY="$c"; break
  fi
done
if [ -z "$PY" ]; then
  echo
  echo "Manca Python 3.9 o superiore."
  echo "Installa gli Strumenti da riga di comando con:  xcode-select --install"
  echo "poi riapri questo file."
  read -r -p "Premi Invio per chiudere..." _
  exit 1
fi

# ffmpeg: serve per l'audio delle camere nel browser e per la diretta.
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
if ! command -v ffmpeg >/dev/null 2>&1 && [ ! -x bin/ffmpeg ]; then
  echo
  echo "ATTENZIONE: ffmpeg non trovato. Funziona tutto, ma senza audio nel browser e senza diretta."
  echo "Per installarlo (serve Internet una volta):  brew install ffmpeg"
  echo "Homebrew si installa da https://brew.sh"
  echo
fi

exec "$PY" server.py --motore "$@"
