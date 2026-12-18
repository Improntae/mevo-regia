#!/usr/bin/env python3
"""Sonda del protocollo di controllo delle Mevo Start.

Da eseguire sul computer collegato alla stessa rete delle camere (es. il Mac motore).
Serve a RICAVARE sul campo l'incapsulamento dei messaggi sul filo (framing), che
nell'app sta nel codice nativo e non e' deducibile staticamente.

Cosa fa:
  1. Scopre le camere via mDNS/Bonjour `_ls-cameraman._tcp.local.` (host + porta).
  2. Si connette in TCP (e, con --ssl, in TLS).
  3. Manda il comando `authorize` provando piu' incapsulamenti e stampa TUTTO
     il grezzo ricevuto (hex + testo), cosi' si capisce come sono delimitati i messaggi.
  4. Se riconosce una risposta JSON sensata, prova `ping` e `start_output_stream`.

Non modifica niente sulla camera (a parte avviare l'output se arriva fin li').
Tutto finisce anche in un log in `captures/`.

Uso:
  python prove/sonda-protocollo.py                 # scopre e sonda la prima Mevo trovata
  python prove/sonda-protocollo.py --host 192.168.1.50 --port 5555
  python prove/sonda-protocollo.py --password XXXX  # se la camera e' protetta
  python prove/sonda-protocollo.py --ssl            # prova in TLS
  python prove/sonda-protocollo.py --client-type 1  # prova un altro tipo di client
"""
import argparse
import json
import os
import socket
import ssl
import struct
import sys
import time
import uuid

QUI = os.path.dirname(os.path.abspath(__file__))
WEBAPP = os.path.dirname(QUI)
sys.path.insert(0, WEBAPP)
import scanner  # per la scoperta mDNS e ip_locali

SERVIZIO = "_ls-cameraman._tcp"
CARTELLA_LOG = os.path.join(os.path.dirname(WEBAPP), "captures")

APP_NAME = "Mevo Studio"
APP_VERSION = "4.3.2"


class Log:
    def __init__(self):
        os.makedirs(CARTELLA_LOG, exist_ok=True)
        self.path = os.path.join(CARTELLA_LOG, "sonda-%s.txt" % time.strftime("%Y%m%d-%H%M%S"))
        self.f = open(self.path, "w", encoding="utf-8")

    def __call__(self, *a):
        riga = " ".join(str(x) for x in a)
        print(riga)
        self.f.write(riga + "\n")
        self.f.flush()


# ------------------------------------------------------------------ scoperta

def scopri(log):
    log("Scopro le camere Mevo (mDNS %s)..." % SERVIZIO)
    locali = scanner.ip_locali()
    res = scanner.scopri_mdns(locali, log)
    camere = [s for s in res["servizi"] if SERVIZIO in s["tipo"]]
    if not camere:
        log("Nessuna camera trovata via Bonjour. Passa --host e --port a mano.")
        log("Servizi visti:", ", ".join(sorted({s["tipo"] for s in res["servizi"]})) or "nessuno")
    for c in camere:
        log("  Mevo:", c["istanza"], "->", ", ".join(c["ip"]), "porta", c["porta"])
        for t in c["txt"]:
            log("     TXT:", t)
    return camere


# ------------------------------------------------------------------ framing di prova

def incornicia(nome, dati):
    """Restituisce i byte da mandare, secondo vari possibili incapsulamenti."""
    if nome == "json+lf":
        return dati + b"\n"
    if nome == "json+crlf":
        return dati + b"\r\n"
    if nome == "json":
        return dati
    if nome == "len32be":
        return struct.pack(">I", len(dati)) + dati
    if nome == "len32le":
        return struct.pack("<I", len(dati)) + dati
    if nome == "len32be+lf":
        return struct.pack(">I", len(dati) + 1) + dati + b"\n"
    if nome == "null":
        return dati + b"\x00"
    raise ValueError(nome)


FRAMINGS = ["json+lf", "json", "len32be", "len32le", "json+crlf", "null"]


def leggi_tutto(s, log, durata=3.0):
    """Legge quello che arriva entro 'durata' secondi e lo mostra (hex + testo)."""
    s.settimeout(0.4)
    fine = time.time() + durata
    buf = b""
    while time.time() < fine:
        try:
            pezzo = s.recv(8192)
        except socket.timeout:
            continue
        except OSError as e:
            log("   (socket chiusa:", e, ")")
            break
        if not pezzo:
            log("   (connessione chiusa dalla camera)")
            break
        buf += pezzo
        fine = time.time() + 1.0  # continua finche' arriva roba
    if buf:
        log("   <-- %d byte" % len(buf))
        log("   hex :", buf[:200].hex())
        log("   test:", buf[:400].decode("utf-8", "replace").replace("\n", "\\n"))
    else:
        log("   <-- (nessuna risposta)")
    return buf


# ------------------------------------------------------------------ comandi

def cmd_authorize(client_type, password):
    return json.dumps({
        "command": "authorize",
        "client_type": client_type,
        "client_id": str(uuid.uuid4()),
        "app_name": APP_NAME,
        "app_version": APP_VERSION,
        "features": 0,
        "password": password or "",
    }, separators=(",", ":")).encode()


def cmd_semplice(nome, extra=None):
    d = {"command": nome}
    if extra:
        d.update(extra)
    return json.dumps(d, separators=(",", ":")).encode()


def connetti(host, port, usa_ssl, log):
    log("Connessione TCP a %s:%d %s..." % (host, port, "(TLS)" if usa_ssl else ""))
    s = socket.create_connection((host, port), timeout=6)
    if usa_ssl:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        s = ctx.wrap_socket(s, server_hostname=host)
        cert = s.getpeercert(binary_form=True)
        if cert:
            import hashlib
            log("   certificato TLS sha256:", hashlib.sha256(cert).hexdigest())
    log("   connesso.")
    return s


def _plausibile(risp):
    return bool(risp) and (b"{" in risp or b"authorized" in risp.lower() or b"error" in risp.lower())


def prova_framing(host, port, usa_ssl, fr, auth, log):
    """Prova UN incapsulamento su una connessione nuova (evita la desincronizzazione)."""
    try:
        s = connetti(host, port, usa_ssl, log)
    except OSError as e:
        log("   connessione fallita:", e)
        return None
    with s:
        leggi_tutto(s, log, 1.0)  # eventuale saluto
        payload = incornicia(fr, auth)
        log("--> '%s' (%d byte): %s" % (fr, len(payload), payload[:16].hex()))
        try:
            s.sendall(payload)
        except OSError as e:
            log("   invio fallito:", e)
            return None
        return leggi_tutto(s, log, 3.0)


def sonda(host, port, usa_ssl, client_type, password, log):
    auth = cmd_authorize(client_type, password)
    log("\nComando authorize (JSON):", auth.decode())

    buona = None
    for fr in FRAMINGS:
        log("\n== incapsulamento '%s' ==" % fr)
        risp = prova_framing(host, port, usa_ssl, fr, auth, log)
        if _plausibile(risp):
            log("   >>> risposta plausibile con l'incapsulamento '%s'" % fr)
            buona = fr
            break

    if not buona:
        log("\nNessun incapsulamento ha prodotto una risposta chiara.")
        log("Se la camera ha chiuso subito: forse vuole TLS (--ssl) o un altro tipo di client (--client-type 0/1/2).")
        log("Log completo in:", log.path)
        return

    # Handshake riuscito: sulla stessa connessione prova ping e avvio output.
    log("\n== handshake completo con '%s' ==" % buona)
    try:
        s = connetti(host, port, usa_ssl, log)
    except OSError as e:
        log("Riconnessione fallita:", e)
        return
    with s:
        leggi_tutto(s, log, 1.0)
        for nome, cmd in [("authorize", auth),
                          ("ping", cmd_semplice("ping")),
                          ("start_output_stream", cmd_semplice("start_output_stream", {"width": 1920, "height": 1080}))]:
            log("\n--> %s: %s" % (nome, cmd.decode()))
            try:
                s.sendall(incornicia(buona, cmd))
            except OSError as e:
                log("   invio fallito:", e)
                break
            leggi_tutto(s, log, 3.0)
    log("\nFatto. Incapsulamento riconosciuto: '%s'. Log completo in: %s" % (buona, log.path))


# ------------------------------------------------------------------ main

def main():
    ap = argparse.ArgumentParser(description="Sonda del protocollo Mevo")
    ap.add_argument("--host")
    ap.add_argument("--port", type=int)
    ap.add_argument("--ssl", action="store_true", help="connessione TLS")
    ap.add_argument("--client-type", type=int, default=0)
    ap.add_argument("--password", default="")
    args = ap.parse_args()

    log = Log()
    log("== Sonda protocollo Mevo ==", time.strftime("%Y-%m-%d %H:%M:%S"))

    host, port = args.host, args.port
    if not host:
        camere = scopri(log)
        if not camere:
            return 1
        prima = camere[0]
        host = prima["ip"][0]
        port = args.port or prima["porta"]

    if not port:
        # Porta di controllo predefinita delle Mevo (Mevo.PORT = 38000 nell'APK).
        port = 38000
        log("Nessuna porta nota: uso la predefinita Mevo 38000 (prova anche --port 38001).")

    sonda(host, port, args.ssl, args.client_type, args.password, log)
    return 0


if __name__ == "__main__":
    sys.exit(main())
