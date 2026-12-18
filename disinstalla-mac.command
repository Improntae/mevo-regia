#!/bin/bash
# Ferma e rimuove il servizio Mevo Regia dal Mac. Non cancella le registrazioni.
PLIST="$HOME/Library/LaunchAgents/com.mevoregia.motore.plist"
echo "Fermo e rimuovo il motore Mevo Regia..."
launchctl unload "$PLIST" 2>/dev/null || true
rm -f "$PLIST"
# Chiude l'eventuale Chrome-motore
pkill -f 'profilo-motore' 2>/dev/null || true
echo "Fatto. I file restano in: $HOME/Library/Application Support/MevoRegia"
echo "(le registrazioni sono in quella cartella, sotto app/registrazioni)"
read -r -p "Premi Invio per chiudere..." _
