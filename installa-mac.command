#!/bin/bash
# Installa Mevo Regia sul Mac come MOTORE sempre attivo (parte al login, si riavvia da solo,
# si aggiorna da GitHub). Doppio clic su questo file.
set -e
SORGENTE="$(cd "$(dirname "$0")" && pwd)"
DEST="$HOME/Library/Application Support/MevoRegia/app"
PLIST="$HOME/Library/LaunchAgents/com.mevoregia.motore.plist"
LOG="$HOME/Library/Logs/MevoRegia.log"
LABEL="com.mevoregia.motore"

echo "== Installazione di Mevo Regia (motore) =="

# Python 3
if ! command -v python3 >/dev/null 2>&1 && [ ! -x /usr/bin/python3 ]; then
  echo
  echo "Manca Python 3. Installa gli Strumenti da riga di comando:  xcode-select --install"
  [ -t 0 ] && read -r -p "Premi Invio per chiudere..." _
  exit 1
fi

# ffmpeg (consigliato)
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
if ! command -v ffmpeg >/dev/null 2>&1; then
  echo "ATTENZIONE: ffmpeg non trovato. Senza, niente audio nel programma e niente diretta."
  echo "Installalo con:  brew install ffmpeg   (Homebrew: https://brew.sh)"
  echo
fi

# Copia i file nell'area di installazione (conserva dati/ e registrazioni/ se gia' presenti)
echo "Copio in: $DEST"
mkdir -p "$DEST"
/usr/bin/rsync -a --delete \
  --exclude 'dati' --exclude 'registrazioni' \
  --exclude 'installa-mac.command' --exclude 'disinstalla-mac.command' \
  "$SORGENTE"/ "$DEST"/
mkdir -p "$DEST/dati" "$DEST/registrazioni"
xattr -dr com.apple.quarantine "$DEST" 2>/dev/null || true
chmod +x "$DEST/avvia-motore-mac.sh" "$DEST"/bin/mediamtx-darwin-*/mediamtx 2>/dev/null || true

# LaunchAgent: parte al login, si riavvia se cade
mkdir -p "$HOME/Library/LaunchAgents"
cat > "$PLIST" <<PLISTEOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/bash</string>
    <string>$DEST/avvia-motore-mac.sh</string>
  </array>
  <key>WorkingDirectory</key><string>$DEST</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>$LOG</string>
  <key>StandardErrorPath</key><string>$LOG</string>
  <key>ProcessType</key><string>Interactive</string>
</dict>
</plist>
PLISTEOF

# (Ri)carica il servizio
launchctl unload "$PLIST" 2>/dev/null || true
launchctl load "$PLIST"

echo
echo "Fatto. Mevo Regia parte da sola e resta sempre attiva."
echo "Apri la regia da qualsiasi dispositivo su:  http://$(ipconfig getifaddr en0 2>/dev/null || echo localhost):8080"
echo "Log del motore: $LOG"
sleep 2
open "http://localhost:8080" 2>/dev/null || true
[ -t 0 ] && read -r -p "Premi Invio per chiudere..." _ || true
