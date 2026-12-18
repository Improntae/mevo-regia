# Mevo Regia

Cabina di regia multicamera per le camere **Logitech Mevo Start**, con un'architettura **motore + telecomandi**: un computer sempre acceso (di norma un **Mac**) fa da *motore* e produce il programma; qualsiasi dispositivo lo **comanda dal browser**.

> Progetto per interoperabilità con le proprie camere Mevo. Non affiliato a Logitech/Mevo.

## Come funziona
- Il **motore** sta sulla rete delle camere: riceve il video (RTMP/SRT), compone il programma (con un Chrome che apre da solo), lo registra e lo manda in diretta.
- La **regia** si apre dal browser di qualsiasi dispositivo (Mac, Windows, iPad, telefono) su `http://INDIRIZZO-DEL-MOTORE:8080`. I telecomandi mandano comandi; il programma lo produce sempre il motore. Lo stato della regia vive nel server (`/api/show`), unica fonte di verità.

## Installazione
Scarica i pacchetti pronti (con MediaMTX e, su Windows, Python e ffmpeg inclusi) dalla pagina Releases, oppure esegui dal codice.

- **Mac (consigliato come motore sempre attivo):** scompatta e doppio clic su `installa-mac.command`. Installa un servizio launchd che parte al login, si riavvia da solo e **si aggiorna da solo da questo repo**. Requisiti: Chrome, Python 3, ffmpeg (`brew install ffmpeg`).
- **Windows:** `Avvia Mevo Regia.bat` (autonomo). **Linux/Raspberry:** `bash avvia-linux.sh`.

Dettagli d'uso in [`LEGGIMI.md`](LEGGIMI.md).

## Struttura
- `server.py` — server del motore: MediaMTX, stato regia (`/api/show`), registrazione, diretta, lancio del Chrome-motore, API REST.
- `static/` — interfaccia (modo **motore** `?engine=1`, modo **telecomando** predefinito).
- `scanner.py` — scansione di rete (mDNS incl. `_ls-cameraman._tcp`, SSDP, porte).
- `aggiornatore.py` — auto-aggiornamento da GitHub (sostituisce solo il codice; `bin/`, `dati/`, `registrazioni/` restano).
- `avvia-*.command/.sh/.bat`, `installa-mac.command` — avvio e installazione.
- `prove/` — strumenti: `simula-camere.ps1` (camere finte per test), `crea-pacchetti.py` (pacchetti), **`sonda-protocollo.py`** (sonda del protocollo delle camere).

## Reverse engineering del protocollo Mevo
Il controllo diretto delle camere (senza l'app) è in sviluppo. Quanto ricavato dall'app Mevo Studio:
- **Scoperta:** mDNS `_ls-cameraman._tcp.local.` (porta nel record SRV; TXT con modello, stato, ecc.).
- **Trasporto:** TCP (TLS opzionale) con messaggi **JSON**, chiave `"command"` (es. `{"command":"authorize",...}`); richieste numerate (requestId).
- **Handshake:** `authorize` → `ping` → comandi (`set_crop`, `start_output_stream`, `start_recording`, …).

L'incapsulamento esatto sul filo è nel codice nativo dell'app: si ricava con `prove/sonda-protocollo.py` eseguito sul motore con una camera reale collegata.

## Licenza
Uso interno. MediaMTX e ffmpeg sono inclusi nei pacchetti con le rispettive licenze.
