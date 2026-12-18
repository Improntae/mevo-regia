#!/usr/bin/env python3
"""Client del protocollo di controllo delle camere Mevo Start.

Modulo che la regia usa per PARLARE con le camere senza l'app Mevo:
scoperta in rete, connessione, handshake, e comandi (inquadratura, output,
registrazione, impostazioni...). Solo libreria standard di Python (3.9+).

STATO: scheletro funzionante. Tre dettagli vanno confermati con una camera reale
tramite `prove/sonda-protocollo.py`; sono isolati qui sotto in un unico punto, così
completare il client = cambiare queste costanti.

=== DA CONFERMARE CON LA SONDA (poi cambiare solo qui) ===
  FRAMING_PREDEFINITO : come sono delimitati i messaggi sul filo.
  CAMPO_ID            : come si correla richiesta/risposta (campo JSON, o None = in ordine).
  CLIENT_TYPE         : il valore di 'client_type' per un client di regia.
Tutto il resto del protocollo (nomi comandi e campi) e' gia' ricavato dall'APK:
vedi docs/protocollo.md.
"""
import json
import socket
import ssl
import struct
import threading
import time
import uuid

try:
    import scanner  # scoperta mDNS (stessa cartella)
except ImportError:  # pragma: no cover - permette l'uso come file singolo
    scanner = None

# ------------------------------------------------------------------ COSTANTI DA CONFERMARE

FRAMING_PREDEFINITO = "len32be"   # ipotesi piu' probabile (protocollo con requestId); la sonda conferma
CAMPO_ID = "id"                   # nome del campo id nel JSON; metti None se la correlazione e' per ordine (FIFO)
CLIENT_TYPE = 0                   # 0/1/2: tipo di client; da confermare

PORTA_CONTROLLO = 38000           # porta di controllo predefinita (Mevo.PORT nell'APK); la scoperta la conferma
APP_NAME = "Mevo Studio"
APP_VERSION = "4.3.2"
SERVIZIO_MDNS = "_ls-cameraman._tcp"
# Campo "command" del JSON (confermato dall'APK: BleController.NOTIFICATION_COMMAND_KEY)
CHIAVE_COMANDO = "command"


# ------------------------------------------------------------------ incapsulamento (framing)

class Framing:
    """Converte messaggi <-> byte sul filo. Sottoclassi per i vari incapsulamenti."""
    def incapsula(self, dati: bytes) -> bytes:
        raise NotImplementedError

    def estrai(self, buffer: bytearray):
        """Toglie dal buffer i messaggi completi. Ritorna (lista_messaggi, buffer_resto)."""
        raise NotImplementedError


class FramingLunghezza(Framing):
    """Prefisso di lunghezza a 4 byte + corpo."""
    def __init__(self, big_endian=True):
        self.fmt = ">I" if big_endian else "<I"

    def incapsula(self, dati):
        return struct.pack(self.fmt, len(dati)) + dati

    def estrai(self, buffer):
        msgs = []
        while len(buffer) >= 4:
            n = struct.unpack(self.fmt, bytes(buffer[:4]))[0]
            if n > 10_000_000 or len(buffer) < 4 + n:
                break
            msgs.append(bytes(buffer[4:4 + n]))
            del buffer[:4 + n]
        return msgs, buffer


class FramingDelimitatore(Framing):
    """Messaggi separati da un delimitatore (es. newline)."""
    def __init__(self, delim=b"\n"):
        self.delim = delim

    def incapsula(self, dati):
        return dati + self.delim

    def estrai(self, buffer):
        msgs = []
        while True:
            i = buffer.find(self.delim)
            if i < 0:
                break
            msgs.append(bytes(buffer[:i]))
            del buffer[:i + len(self.delim)]
        return msgs, buffer


FRAMING = {
    "len32be": FramingLunghezza(big_endian=True),
    "len32le": FramingLunghezza(big_endian=False),
    "lf": FramingDelimitatore(b"\n"),
    "crlf": FramingDelimitatore(b"\r\n"),
    "null": FramingDelimitatore(b"\x00"),
}


# ------------------------------------------------------------------ scoperta

class Camera:
    """Una Mevo trovata in rete, con i dati del record TXT (vedi BonjourConstants)."""
    def __init__(self, istanza, host, port, txt):
        self.istanza = istanza
        self.host = host
        self.port = port
        self.txt = txt  # dict chiave->valore dal record TXT

    @property
    def nome(self):
        return self.txt.get("camera_name") or self.txt.get("broadcaster_name") or self.istanza.split(".")[0]

    @property
    def modello(self):
        return self.txt.get("model", "?")

    @property
    def protetta(self):
        return self.txt.get("password_protected") in ("1", "true", "True")

    def __repr__(self):
        return "Camera(%s %s %s:%d)" % (self.nome, self.modello, self.host, self.port)


def _txt_a_dict(voci):
    d = {}
    for v in voci or []:
        if "=" in v:
            k, _, val = v.partition("=")
            d[k.strip()] = val.strip()
    return d


def scopri_camere(log=lambda *a: None, timeout_extra=False):
    """Trova le Mevo via mDNS `_ls-cameraman._tcp`. Ritorna una lista di Camera."""
    if scanner is None:
        raise RuntimeError("scanner.py non disponibile: passa host/porta a mano")
    locali = scanner.ip_locali()
    res = scanner.scopri_mdns(locali, log)
    camere = []
    for s in res["servizi"]:
        if SERVIZIO_MDNS not in s["tipo"]:
            continue
        host = (s["ip"] or [None])[0]
        if host and s["porta"]:
            camere.append(Camera(s["istanza"], host, s["porta"], _txt_a_dict(s["txt"])))
    return camere


# ------------------------------------------------------------------ connessione

class ErroreMevo(Exception):
    pass


class ConnessioneCamera:
    """Connessione a una camera: handshake e invio comandi con risposta."""

    def __init__(self, host, port, ssl_attivo=False, framing=None,
                 client_type=CLIENT_TYPE, app_name=APP_NAME, app_version=APP_VERSION,
                 campo_id=CAMPO_ID, on_notifica=None, on_disconnessa=None):
        self.host = host
        self.port = port
        self.ssl_attivo = ssl_attivo
        self.framing = FRAMING[framing] if isinstance(framing, str) else (framing or FRAMING[FRAMING_PREDEFINITO])
        self.client_type = client_type
        self.app_name = app_name
        self.app_version = app_version
        self.campo_id = campo_id
        self.on_notifica = on_notifica          # callback(dict) per i messaggi non richiesti
        self.on_disconnessa = on_disconnessa    # callback(Exception|None)

        self._sock = None
        self._buffer = bytearray()
        self._in_attesa = {}        # id -> {"event":..., "risposta":...}
        self._coda_fifo = []        # per correlazione per ordine (campo_id None)
        self._lock = threading.Lock()
        self._contatore = 0
        self._vivo = False
        self._reader = None
        self._keepalive = None

    # -------------------------------------------------- ciclo di vita
    def connetti(self, timeout=6):
        s = socket.create_connection((self.host, self.port), timeout=timeout)
        if self.ssl_attivo:
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            s = ctx.wrap_socket(s, server_hostname=self.host)
        s.settimeout(None)
        self._sock = s
        self._vivo = True
        self._reader = threading.Thread(target=self._ciclo_lettura, daemon=True)
        self._reader.start()
        return self

    def chiudi(self):
        self._vivo = False
        if self._keepalive:
            self._keepalive.set()
        try:
            if self._sock:
                self._sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            if self._sock:
                self._sock.close()
        except OSError:
            pass

    def __enter__(self):
        return self.connetti()

    def __exit__(self, *a):
        self.chiudi()

    # -------------------------------------------------- lettura
    def _ciclo_lettura(self):
        errore = None
        try:
            while self._vivo:
                dati = self._sock.recv(65536)
                if not dati:
                    break
                self._buffer.extend(dati)
                msgs, self._buffer = self.framing.estrai(self._buffer)
                for m in msgs:
                    self._smista(m)
        except OSError as e:
            errore = e
        finally:
            self._vivo = False
            # sblocca chi aspetta
            with self._lock:
                for p in self._in_attesa.values():
                    p["risposta"] = {"error": "disconnected"}
                    p["event"].set()
                for p in self._coda_fifo:
                    p["risposta"] = {"error": "disconnected"}
                    p["event"].set()
            if self.on_disconnessa:
                self.on_disconnessa(errore)

    def _smista(self, raw):
        try:
            msg = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            if self.on_notifica:
                self.on_notifica({"_grezzo": raw.hex()})
            return
        # risposta a una richiesta?
        if self.campo_id and isinstance(msg, dict) and self.campo_id in msg:
            with self._lock:
                p = self._in_attesa.pop(msg[self.campo_id], None)
            if p:
                p["risposta"] = msg
                p["event"].set()
                return
        elif not self.campo_id:
            with self._lock:
                p = self._coda_fifo.pop(0) if self._coda_fifo else None
            if p:
                p["risposta"] = msg
                p["event"].set()
                return
        # altrimenti e' una notifica spontanea (stato camera, ecc.)
        if self.on_notifica:
            self.on_notifica(msg)

    # -------------------------------------------------- invio
    def invia(self, comando, attendi=True, timeout=8, **campi):
        if not self._vivo:
            raise ErroreMevo("non connesso")
        corpo = {CHIAVE_COMANDO: comando}
        corpo.update(campi)
        p = {"event": threading.Event(), "risposta": None}
        with self._lock:
            if self.campo_id:
                self._contatore += 1
                ident = self._contatore
                corpo[self.campo_id] = ident
                if attendi:
                    self._in_attesa[ident] = p
            elif attendi:
                self._coda_fifo.append(p)
        dati = self.framing.incapsula(json.dumps(corpo, separators=(",", ":")).encode())
        try:
            self._sock.sendall(dati)
        except OSError as e:
            raise ErroreMevo("invio fallito: %s" % e)
        if not attendi:
            return None
        if not p["event"].wait(timeout):
            with self._lock:
                self._in_attesa.pop(corpo.get(self.campo_id), None)
                if p in self._coda_fifo:
                    self._coda_fifo.remove(p)
            raise ErroreMevo("timeout in attesa della risposta a '%s'" % comando)
        r = p["risposta"]
        if isinstance(r, dict) and r.get("error"):
            raise ErroreMevo("la camera ha risposto errore: %s" % r.get("error"))
        return r

    # -------------------------------------------------- handshake e comandi
    # Nomi comando e campi ricavati dall'APK (docs/protocollo.md).

    def authorize(self, password=""):
        return self.invia("authorize", client_type=self.client_type, client_id=str(uuid.uuid4()),
                          app_name=self.app_name, app_version=self.app_version, features=0, password=password or "")

    def ping(self):
        return self.invia("ping")

    def start_output_stream(self, width=1920, height=1080):
        return self.invia("start_output_stream", width=width, height=height)

    def stop_output_stream(self):
        return self.invia("stop_output_stream")

    def start_recording(self):
        return self.invia("start_recording")

    def stop_recording(self):
        return self.invia("stop_recording")

    def get_settings(self):
        return self.invia("get_settings")

    def reboot(self):
        return self.invia("reboot", attendi=False)

    def set_crop(self, path, rect, transition_type=0, stream_time_sec=0.0, transition_aray=None):
        """Inquadratura/zoom digitale. ATTENZIONE: campi da verificare (set_crop usa
        path, transition_type, stream_time_sec, transition_aray; il rettangolo e' normalizzato)."""
        return self.invia("set_crop", path=path, transition_type=transition_type,
                          stream_time_sec=stream_time_sec, transition_aray=transition_aray or [rect])

    # -------------------------------------------------- keepalive
    def avvia_keepalive(self, intervallo=5):
        self._keepalive = threading.Event()

        def ciclo():
            while self._vivo and not self._keepalive.wait(intervallo):
                try:
                    self.ping()
                except ErroreMevo:
                    break
        threading.Thread(target=ciclo, daemon=True).start()


# ------------------------------------------------------------------ uso rapido / CLI

def _cli():
    import argparse
    ap = argparse.ArgumentParser(description="Client protocollo Mevo (scoperta e handshake)")
    ap.add_argument("comando", nargs="?", default="scopri", choices=["scopri", "connetti"])
    ap.add_argument("--host")
    ap.add_argument("--port", type=int)
    ap.add_argument("--ssl", action="store_true")
    ap.add_argument("--framing", default=FRAMING_PREDEFINITO, choices=list(FRAMING))
    ap.add_argument("--client-type", type=int, default=CLIENT_TYPE)
    ap.add_argument("--password", default="")
    args = ap.parse_args()

    camere = []
    if not args.host:
        print("Scopro le camere Mevo...")
        camere = scopri_camere(print)
        for c in camere:
            print(" ", c, "protetta" if c.protetta else "")
        if args.comando == "scopri":
            return
        if not camere:
            print("Nessuna camera. Passa --host e --port.")
            return

    host = args.host or camere[0].host
    port = args.port or (camere[0].port if camere else PORTA_CONTROLLO)
    print("Connessione a %s:%d (framing=%s)..." % (host, port, args.framing))
    c = ConnessioneCamera(host, port, ssl_attivo=args.ssl, framing=args.framing,
                          client_type=args.client_type, on_notifica=lambda m: print("  notifica:", m))
    try:
        c.connetti()
        print("authorize:", c.authorize(args.password))
        print("ping:", c.ping())
    except (ErroreMevo, OSError) as e:
        print("ERRORE:", e)
        print("Se non risponde, ricava l'incapsulamento con prove/sonda-protocollo.py e cambia FRAMING_PREDEFINITO.")
    finally:
        time.sleep(0.5)
        c.chiudi()


if __name__ == "__main__":
    _cli()
