#!/bin/bash
# Installa il motore Mevo Regia sul Mac PARTENDO DAL REPO (il repo non contiene i binari).
# Scarica MediaMTX per macOS, controlla i requisiti, poi installa il servizio sempre-attivo.
#
# Uso (sul Mac):
#   git clone https://github.com/Improntae/mevo-regia.git
#   cd mevo-regia
#   bash bootstrap-mac.sh
set -e
cd "$(dirname "$0")"
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"

echo "== Bootstrap motore Mevo Regia =="

# Architettura -> binario MediaMTX giusto
ARCH="$(uname -m)"
case "$ARCH" in
  arm64)  MARCH="arm64" ;;
  x86_64) MARCH="amd64" ;;
  *) echo "Architettura non gestita: $ARCH"; exit 1 ;;
esac
DEST="bin/mediamtx-darwin-$MARCH"

# Python 3
if ! command -v python3 >/dev/null 2>&1 && [ ! -x /usr/bin/python3 ]; then
  echo "Manca Python 3. Installa gli Strumenti da riga di comando:  xcode-select --install"
  exit 1
fi

# MediaMTX (dal repo ufficiale bluenviron/mediamtx)
if [ ! -x "$DEST/mediamtx" ]; then
  echo "Scarico MediaMTX (darwin $MARCH)..."
  mkdir -p "$DEST"
  URL="$(curl -fsSL https://api.github.com/repos/bluenviron/mediamtx/releases/latest \
    | grep -oE "https://[^\"]*_darwin_${MARCH}\.tar\.gz" | head -1)"
  if [ -z "$URL" ]; then echo "Non trovo il pacchetto MediaMTX per $MARCH"; exit 1; fi
  curl -fsSL "$URL" -o /tmp/mevo_mtx.tar.gz
  tar -xzf /tmp/mevo_mtx.tar.gz -C "$DEST" mediamtx LICENSE
  chmod +x "$DEST/mediamtx"
  rm -f /tmp/mevo_mtx.tar.gz
  echo "  MediaMTX pronto in $DEST"
else
  echo "MediaMTX gia' presente."
fi

# ffmpeg (consigliato: audio del programma + diretta)
if ! command -v ffmpeg >/dev/null 2>&1; then
  echo "ATTENZIONE: ffmpeg non trovato. Senza, il programma esce senza audio e niente diretta."
  echo "Installalo con:  brew install ffmpeg"
fi

# Chrome (serve al motore per comporre il programma)
if [ ! -d "/Applications/Google Chrome.app" ] && [ ! -d "/Applications/Chromium.app" ] \
   && [ ! -d "/Applications/Microsoft Edge.app" ] && [ ! -d "/Applications/Brave Browser.app" ]; then
  echo "ATTENZIONE: non trovo Chrome/Chromium/Edge/Brave. Il motore ne ha bisogno: installa Google Chrome."
fi

chmod +x avvia-motore-mac.sh installa-mac.command 2>/dev/null || true
echo
echo "Installo il servizio sempre-attivo..."
bash installa-mac.command
