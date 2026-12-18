# Mevo Regia

Cabina di regia multicamera per le Mevo Start. **Un motore sempre acceso produce il programma; tu lo comandi dal browser di qualsiasi dispositivo.**

## Come funziona
- Un computer fa da **motore**, sulla stessa rete delle camere (pensato per un **Mac** sempre acceso; va anche Windows o un Raspberry). Il motore riceve il video, scopre le camere, **compone il programma** (con un Chrome che apre da solo) e lo registra/manda in diretta.
- La **regia la apri da qualsiasi dispositivo**: Mac, Windows, iPad, telefono → browser su `http://INDIRIZZO-DEL-MOTORE:8080`. Questi dispositivi sono telecomandi: mandano i comandi, ma **il programma lo produce sempre il Mac**. Così puoi passarti il controllo tra più schermi e, se un dispositivo si scollega, la diretta non si ferma.

## Installare il motore sul Mac (sempre attivo)
Requisiti: **Chrome** (o Chromium/Edge), **Python 3** (se manca, il Mac propone gli "Strumenti da riga di comando": accetta) e **ffmpeg** (`brew install ffmpeg`; Homebrew da https://brew.sh).

1. Scompatta `MevoRegia-mac.zip` sul Mac.
2. Doppio clic su **installa-mac.command** (se bloccato: tasto destro → Apri).

Il motore ora parte da solo a ogni accensione, si riavvia se cade, e **si aggiorna da solo** (vedi sotto). Apre un Chrome che mostra il programma: **lascialo aperto** (serve a produrre video e audio; puoi spostarlo in un angolo o su un secondo schermo).

Per toglierlo: **disinstalla-mac.command** (non cancella le registrazioni).
Log del motore: `~/Library/Logs/MevoRegia.log`.

### In alternativa, motore su Windows o Linux
- Windows: `MevoRegia-windows.zip`, doppio clic su **Avvia Mevo Regia.bat** (Python e ffmpeg inclusi; serve Chrome).
- Linux/Raspberry: `sudo apt install python3 ffmpeg chromium-browser`, poi `bash avvia-linux.sh`.

## Aprire la regia (da qualsiasi dispositivo)
Sullo stesso Wi-Fi/rete del motore, apri nel browser `http://INDIRIZZO-DEL-MOTORE:8080` (l'indirizzo è nella scheda Camere e nel log). Puoi aprirla su più dispositivi insieme.

## Collegare le Mevo
Scheda **Camere**: per ogni camera copia nell'app Mevo gli indirizzi mostrati:
- **RTMP:** server `rtmp://IP-MOTORE:1935/live`, chiave `cam1` (poi `cam2`, `cam3`).
- **SRT:** `srt://IP-MOTORE:8890?streamid=publish:live/cam1`.

Avvia lo stream dall'app: in pochi secondi la camera compare. (Lo stream oggi si avvia una volta dall'app; i comandi diretti alla camera — zoom nativo, esposizione, avvio stream senza app — arriveranno col protocollo già individuato, vedi `docs/protocollo.md`.)

## Usare la regia
- Tocca un riquadro → va in **anteprima**; poi **TAGLIO** (stacco) o **AUTO** (dissolvenza). Da tastiera: `1 2 3`, `Spazio`, `Invio`, `Maiusc`+numero.
- **Inquadratura** per camera (zoom/spostamento digitali): trascina sull'anteprima, cursori o preset P1–P3.
- **Audio**: il mixer segue il video o lo regoli a mano.
- **REC** registra (programma e, se scelto, ogni camera separata). **DIRETTA** (doppio tocco di conferma) verso YouTube/Facebook/qualsiasi RTMP o SRT.
- Tutto questo comanda il motore del Mac: lo stesso programma per tutti i dispositivi.

## Aggiornamenti automatici
Il motore controlla periodicamente il repository del progetto e, quando c'è una versione nuova, **la scarica e si riavvia da solo** (binari e registrazioni restano intatti). Si può forzare il controllo dalla scheda Uscite. La configurazione è in `dati/config.json` sezione `aggiornamenti` (`repo`, `branch`, `attivo`, `intervallo_min`).

## Porte usate
`8080` interfaccia, `1935` RTMP, `8890/udp` SRT, `8889` + `8189/udp` WebRTC, `8554` RTSP interno.

## Problemi comuni
- **"Il motore non sta ancora producendo il programma":** il Mac è acceso? Il Chrome-motore è aperto? Le camere trasmettono?
- **"Il programma esce senza audio":** tieni aperta e non minimizzata la finestra del Chrome-motore; verifica ffmpeg sul Mac.
- **Camera "In attesa del segnale":** l'indirizzo nell'app Mevo deve essere quello del motore (scheda Camere); controlla il firewall del Mac (connessioni in entrata).
- **Anteprime a scatti (su un dispositivo lento):** scheda Uscite → "Ricodifica anche il video".
