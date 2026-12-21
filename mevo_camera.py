#!/usr/bin/env python3
"""Client del protocollo di controllo delle camere Mevo Start.

Modulo che la regia usa per PARLARE con le camere senza l'app Mevo:
scoperta in rete, connessione, handshake, e comandi (inquadratura, output,
registrazione, impostazioni...). Solo libreria standard di Python (3.9+).

STATO: framing CONFERMATO dal reverse della libreria nativa (vedi docs/protocollo.md):
protocollo "cameraman" su porta 38000, solo-TLS, messaggi incapsulati come
  b"CMAN" + <u32 big-endian = lunghezza del JSON> + JSON
envelope JSON con chiave "command". AUTENTICAZIONE: primo comando `authorize`
(client_type/client_id/app_name/app_version/features/password); poi get_settings/set_settings.

=== DA CONFERMARE CON UNA CAMERA REALE (prova-vecchio-protocollo.py) ===
  CAMPO_ID : come la camera correla richiesta/risposta. Dalla risposta di get_settings
             si vede se c'e' un campo id/type da usare; per ora None = correlazione FIFO.
Nomi comandi e campi impostazioni sono ricavati dall'APK/nativo (docs/protocollo.md).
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

FRAMING_PREDEFINITO = "cman"      # confermato dal reverse: magic "CMAN" + u32 BE len + JSON
CAMPO_ID = None                   # correlazione FIFO finche' non vediamo la struttura della risposta
SSL_PREDEFINITO = True            # la 38000 accetta solo TLS (cert self-signed, non verificato)

PORTA_CONTROLLO = 38000           # porta di controllo (servizio _ls-cameraman)
SERVIZIO_MDNS = "_ls-cameraman._tcp"
# Chiave del comando nel JSON (confermata nel nativo: json["command"] = nome)
CHIAVE_COMANDO = "command"

# AUTENTICAZIONE: il PRIMO comando dopo il TLS e' `authorize` (CommandAuthorize), non `start`
# (che e' codice legacy, deprecato: risponde error_code 31). Vedi docs/protocollo.md.
CLIENT_ID = str(uuid.uuid4())          # identificatore stabile del nostro client per la sessione
APP_NAME = "mevo(android;34;Google;Pixel 7)"
APP_VERSION = "4.3.2"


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


class FramingCMAN(Framing):
    """Protocollo "cameraman" delle Mevo: magic b"CMAN" + u32 big-endian (lunghezza del
    JSON) + JSON. Ricavato dal reverse di libnative-lib.so (NetworkCommand::setData,
    costante 0x26e250 = 'CMAN'); vedi docs/protocollo.md."""
    MAGIC = b"CMAN"

    def incapsula(self, dati):
        return self.MAGIC + struct.pack(">I", len(dati)) + dati

    def estrai(self, buffer):
        msgs = []
        while len(buffer) >= 8:
            if bytes(buffer[:4]) != self.MAGIC:
                i = buffer.find(self.MAGIC, 1)   # resincronizza al prossimo magic
                if i < 0:
                    del buffer[:max(0, len(buffer) - 3)]
                    break
                del buffer[:i]
                continue
            n = struct.unpack(">I", bytes(buffer[4:8]))[0]
            if n > 10_000_000 or len(buffer) < 8 + n:
                break
            msgs.append(bytes(buffer[8:8 + n]))
            del buffer[:8 + n]
        return msgs, buffer


FRAMING = {
    "cman": FramingCMAN(),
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

    def __init__(self, host, port, ssl_attivo=SSL_PREDEFINITO, framing=None,
                 campo_id=CAMPO_ID, on_notifica=None, on_disconnessa=None):
        self.host = host
        self.port = port
        self.ssl_attivo = ssl_attivo
        self.framing = FRAMING[framing] if isinstance(framing, str) else (framing or FRAMING[FRAMING_PREDEFINITO])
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
        if isinstance(r, dict):
            if r.get("error"):   # disconnessione segnata dal lettore
                raise ErroreMevo("disconnesso: %s" % r.get("error"))
            if r.get("result") is False:   # la camera ha rifiutato (es. Unauthorized)
                raise ErroreMevo("comando '%s' rifiutato: %s (code %s)" % (
                    comando, r.get("error_description"), r.get("error_code")))
        return r

    # -------------------------------------------------- comandi (vecchio protocollo)
    # Nomi reali ricavati dal nativo (OldCommandsTypes / stringhe in libnative-lib.so) e dal
    # Java (com.mevo.cameraman.command). Vedi docs/protocollo.md.

    def authorize(self, password="", client_id=None, app_name=APP_NAME,
                  app_version=APP_VERSION, client_type=2, features=43):
        """AUTENTICA la connessione: e' il PRIMO comando dopo il TLS. Ricavato dal reverse
        (CommandAuthorize / CommandAuthorizeJsonAdapter + ordine di connessione): chiavi
        client_type(=2), client_id(UUID), app_name, app_version, features(=43), password.
        Dopo un authorize con result:true, get_settings/set_settings sono autorizzati
        (prima tornano result:false error_code 2 "Unauthorized")."""
        return self.invia("authorize", client_type=int(client_type),
                          client_id=str(client_id or CLIENT_ID), app_name=str(app_name),
                          app_version=str(app_version), features=int(features),
                          password=str(password))

    def autentica(self, password):
        """Alias: autentica con la password della camera (comando authorize)."""
        return self.authorize(password=password)

    def start(self, camera_password="", stream_width=1920, stream_height=1080, enc_type=1,
              force=False, ping_interval=10000, sync_session_id=0, zixi_full_fov_url=""):
        """LEGACY: comando `start` del vecchio protocollo nativo (CameraCommandStart). NON e'
        l'autenticazione (per quella usa authorize): nel firmware attuale e' deprecato e
        risponde error_code 31 "Invalid command syntax". Tenuto per riferimento/diagnostica."""
        return self.invia("start", camera_password=camera_password,
                          stream_width=int(stream_width), stream_height=int(stream_height),
                          enc_type=int(enc_type), force=bool(force),
                          ping_interval=int(ping_interval), sync_session_id=int(sync_session_id),
                          zixi_full_FOV_URL=str(zixi_full_fov_url))

    def get_settings(self):
        """Legge tutte le impostazioni della camera (esposizione, colore, audio...)."""
        return self.invia("get_settings")

    def set_settings(self, impostazioni):
        """Imposta uno o piu' campi. Chiavi = CameraSettingsFieldNames:
        ev_correction, exposure_mode, iso_limit, white_balance_preset,
        white_balance_color_temp, brightness_level, contrast_level, saturation_level,
        sharpness_level, hue_level, audio_enhancement_enabled, ..."""
        return self.invia("set_settings", **(impostazioni or {}))

    def set_crop(self, **campi):
        """Inquadratura/zoom digitale (rettangolo normalizzato + transizione).
        Campi esatti da rifinire con get_settings / una cattura reale."""
        return self.invia("set_crop", **campi)

    def stream_config(self, **campi):
        return self.invia("stream_config", **campi)

    def start_program_stream(self, **campi):
        return self.invia("start_program_stream", **campi)

    def stop_program_stream(self):
        return self.invia("stop_program_stream")

    def set_studio_mode(self, attivo=True):
        return self.invia("set_studio_mode", studio_mode=bool(attivo))

    def gfx_get(self):
        return self.invia("gfx_get")

    def set_time(self, epoch=None):
        return self.invia("set_time", time=int(epoch if epoch is not None else time.time()))

    def set_audio_enhancement(self, attivo=True):
        return self.invia("set_audio_enhancement_enabled_async",
                          audio_enhancement_enabled=bool(attivo), attendi=False)


# ------------------------------------------------------------------ uso rapido / CLI

def _cli():
    import argparse
    ap = argparse.ArgumentParser(description="Client protocollo Mevo (framing CMAN, porta 38000)")
    ap.add_argument("comando", nargs="?", default="scopri", choices=["scopri", "get_settings"])
    ap.add_argument("--host")
    ap.add_argument("--port", type=int, default=PORTA_CONTROLLO)
    ap.add_argument("--no-ssl", action="store_true")
    ap.add_argument("--framing", default=FRAMING_PREDEFINITO, choices=list(FRAMING))
    ap.add_argument("--password", default="", help="password della camera (per il comando start)")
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
            print("Nessuna camera. Passa --host.")
            return

    host = args.host or camere[0].host
    port = args.port or (camere[0].port if camere else PORTA_CONTROLLO)
    print("Connessione a %s:%d (framing=%s, TLS=%s)..." % (host, port, args.framing, not args.no_ssl))
    c = ConnessioneCamera(host, port, ssl_attivo=not args.no_ssl, framing=args.framing,
                          on_notifica=lambda m: print("  notifica:", m))
    try:
        c.connetti()
        if args.password:
            print("authorize:", c.authorize(password=args.password))
        print("get_settings:", c.get_settings())
    except (ErroreMevo, OSError) as e:
        print("ERRORE:", e)
    finally:
        time.sleep(0.5)
        c.chiudi()


if __name__ == "__main__":
    _cli()
