#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Prova del VECCHIO protocollo di controllo Mevo (porta 38000, servizio _ls-cameraman).

FRAMING RICAVATO dal reverse di libnative-lib.so (NetworkCommand::setData @0x8c9284):
  messaggio = b"CMAN" + <u32 big-endian = lunghezza del JSON> + <JSON UTF-8>
  (il magic "CMAN" = cameraman; la lunghezza e' quella del solo corpo JSON).
  envelope JSON con chiave "command" = nome del comando.

Questo script lo prova su una camera VERA con `get_settings` (SOLA LETTURA, non cambia
nulla) e stampa la risposta grezza. Tiene un paio di varianti di sicurezza.

Uso (sul Mac, stessa rete delle camere):
  python3 prova-vecchio-protocollo.py --host 192.168.1.47
  python3 prova-vecchio-protocollo.py --host 192.168.1.47 --command get_settings
"""
import argparse
import json
import socket
import ssl
import struct
import time

MAGIC = b"CMAN"


def varianti(comando):
    base = {"command": comando}
    pj = json.dumps(base, separators=(",", ":")).encode()
    pj_id = json.dumps(dict(base, id=1), separators=(",", ":")).encode()
    out = [
        # Principale: CMAN + lunghezza(JSON) big-endian + JSON
        ("CMAN+len(JSON)", MAGIC + struct.pack(">I", len(pj)) + pj),
        # Con un id nel JSON (se la camera correla per id)
        ("CMAN+len +id", MAGIC + struct.pack(">I", len(pj_id)) + pj_id),
        # Sicurezza: lunghezza = totale (header incluso)
        ("CMAN+len totale", MAGIC + struct.pack(">I", len(pj) + 8) + pj),
    ]
    return out


def leggi(sock, secs=3.0):
    sock.settimeout(0.5)
    fine = time.time() + secs
    buf = b""
    while time.time() < fine:
        try:
            p = sock.recv(8192)
        except socket.timeout:
            continue
        except OSError:
            break
        if not p:
            break
        buf += p
        fine = time.time() + 1.0
    return buf


def connetti(host, port, usa_ssl):
    s = socket.create_connection((host, port), timeout=6)
    if usa_ssl:
        ctx = ssl._create_unverified_context()
        s = ctx.wrap_socket(s, server_hostname=host)
    return s


def mostra_risposta(r):
    if len(r) >= 8 and r[:4] == MAGIC:
        ln = struct.unpack(">I", r[4:8])[0]
        corpo = r[8:8 + ln]
        return "RISPOSTA CMAN  len=%d  JSON=%s" % (ln, corpo.decode("utf-8", "replace")[:600])
    return "grezzo %d byte  hex=%s  testo=%s" % (len(r), r[:16].hex(), r[:400].decode("utf-8", "replace").replace("\n", "\\n"))


def prova(host, port, usa_ssl, comando):
    print("\n### %s:%d %s  comando=%s" % (host, port, "TLS" if usa_ssl else "plain", comando))
    for nome, msg in varianti(comando):
        try:
            s = connetti(host, port, usa_ssl)
        except OSError as e:
            print("  [%-16s] connessione fallita: %s" % (nome, e))
            continue
        with s:
            salve = leggi(s, 0.8)
            if salve:
                print("  (saluto iniziale: %d byte  %s)" % (len(salve), salve[:64].hex()))
            try:
                s.sendall(msg)
            except OSError as e:
                print("  [%-16s] invio fallito: %s" % (nome, e))
                continue
            r = leggi(s, 3.0)
            print("  [%-16s] (inviati %d byte) <- %s" % (nome, len(msg), mostra_risposta(r) if r else "(nessuna risposta)"))


def main():
    ap = argparse.ArgumentParser(description="Prova del vecchio protocollo Mevo (38000, framing CMAN)")
    ap.add_argument("--host", required=True, help="IP della camera, es. 192.168.1.47")
    ap.add_argument("--port", type=int, default=38000)
    ap.add_argument("--command", default="get_settings", help="comando (default get_settings, sola lettura)")
    ap.add_argument("--no-ssl", action="store_true", help="prova solo in chiaro")
    a = ap.parse_args()
    if not a.no_ssl:
        prova(a.host, a.port, True, a.command)
    prova(a.host, a.port, False, a.command)
    print("\nFatto. Se vedi 'RISPOSTA CMAN' con un JSON: il protocollo e' sbloccato. Mandami l'output.")


if __name__ == "__main__":
    main()
