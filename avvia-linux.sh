#!/bin/bash
# Mevo Regia - avvio su Linux (anche Raspberry Pi).
# Uso:  bash avvia-linux.sh
cd "$(dirname "$0")" || exit 1

chmod +x bin/mediamtx-linux-*/mediamtx 2>/dev/null

if ! command -v python3 >/dev/null 2>&1; then
  echo "Manca Python 3. Installalo con:  sudo apt install -y python3   (o il gestore della tua distro)"
  exit 1
fi

if ! command -v ffmpeg >/dev/null 2>&1 && [ ! -x bin/ffmpeg ]; then
  echo "ATTENZIONE: ffmpeg non trovato: niente audio nel browser e niente diretta."
  echo "Installalo con:  sudo apt install -y ffmpeg"
  echo
fi

exec python3 server.py --motore "$@"
