#!/bin/bash
# Mevo Regia - Importa clip (gira su un PC/Mac "telecomando", NON sul motore).
# Inserisci una SD alla volta, poi segui la pagina che si apre nel browser.
cd "$(dirname "$0")" || exit 1
echo "Importa clip: tra poco si apre la pagina nel browser. Per chiudere, chiudi questa finestra."
exec python3 importa_clip.py "$@"
