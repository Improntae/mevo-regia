#!/usr/bin/env python3
"""Mevo Regia: server locale per la regia multicamera delle Mevo Start.

Gira sul computer collegato alla rete delle camere (pensato per macOS, funziona anche
su Windows e Linux). Solo libreria standard di Python 3.9+.

- MediaMTX riceve il video delle camere (RTMP o SRT) e lo passa al browser via WebRTC.
- ffmpeg (se presente) converte l'audio per il browser e manda in diretta il programma.
- Il browser fa la regia: anteprima, programma, transizioni, inquadratura, audio.
"""
import argparse
import collections
import json
import mimetypes
import os
import platform
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# Assicura che scanner.py (stessa cartella) sia importabile anche con Python incorporato.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import scanner
import aggiornatore

# Alcuni sistemi non hanno .svg (e altri) nel registro MIME: senza questo il server
# li manda come application/octet-stream e il browser non mostra il logo (immagine rotta).
for _ext, _mt in ((".svg", "image/svg+xml"), (".js", "text/javascript"), (".mjs", "text/javascript"),
                  (".css", "text/css"), (".json", "application/json"), (".wasm", "application/wasm")):
    mimetypes.add_type(_mt, _ext)

VERSIONE = "1.1.0"
BASE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(BASE, "static")
DATI = os.path.join(BASE, "dati")
FILE_CONFIG = os.path.join(DATI, "config.json")
FILE_MEDIAMTX = os.path.join(DATI, "mediamtx.yml")
CARTELLA_REG = os.path.join(BASE, "registrazioni")
SISTEMA = platform.system()
# Token di avvio: cambia ad ogni (ri)avvio del processo (anche dopo l'os.execv dell'aggiornatore).
# I client lo leggono da /api/stato: quando cambia, sanno che il motore e' ripartito e rifanno
# da soli le connessioni WebRTC (camere + programma), senza che l'utente ricarichi la pagina.
AVVIO = str(int(time.time() * 1000))

PORTA_RTSP = 8554
PORTA_RTMP = 1935
PORTA_SRT = 8890
PORTA_WEBRTC = 8889
PORTA_WEBRTC_UDP = 8189
API_MEDIAMTX = "http://127.0.0.1:9997"

CONFIG_PREDEFINITA = {
    "camere": [
        {"id": "cam1", "nome": "Mevo 1", "ip": "", "modo": "invio", "url_prelievo": ""},
        {"id": "cam2", "nome": "Mevo 2", "ip": "", "modo": "invio", "url_prelievo": ""},
        {"id": "cam3", "nome": "Mevo 3", "ip": "", "modo": "invio", "url_prelievo": ""},
    ],
    "uscita": {"larghezza": 1920, "altezza": 1080, "fps": 30, "bitrate_kbps": 6000},
    "diretta": {"url": "", "chiave": ""},
    "audio_per_browser": True,
    "transcodifica_video": False,
}


# ------------------------------------------------------------------ utilita'

def leggi_config():
    try:
        with open(FILE_CONFIG, encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        cfg = {}
    unita = json.loads(json.dumps(CONFIG_PREDEFINITA))
    for k, v in cfg.items():
        if isinstance(v, dict) and isinstance(unita.get(k), dict):
            unita[k].update(v)
        else:
            unita[k] = v
    return unita


def salva_config(cfg):
    os.makedirs(DATI, exist_ok=True)
    tmp = FILE_CONFIG + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, FILE_CONFIG)


def trova_ffmpeg():
    nome = "ffmpeg.exe" if SISTEMA == "Windows" else "ffmpeg"
    candidati = [os.environ.get("MEVO_FFMPEG", ""), os.path.join(BASE, "bin", nome), shutil.which("ffmpeg") or ""]
    if SISTEMA == "Darwin":
        candidati += ["/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg"]
    for c in candidati:
        if c and os.path.isfile(c):
            return c
    return None


def trova_mediamtx():
    if os.environ.get("MEVO_MEDIAMTX"):
        return os.environ["MEVO_MEDIAMTX"]
    macchina = platform.machine().lower()
    arch = "arm64" if macchina in ("arm64", "aarch64") else "amd64"
    if SISTEMA == "Darwin":
        rel = "mediamtx-darwin-%s/mediamtx" % arch
    elif SISTEMA == "Windows":
        rel = "mediamtx-windows-amd64/mediamtx.exe"
    else:
        rel = "mediamtx-linux-%s/mediamtx" % arch
    percorso = os.path.join(BASE, "bin", rel)
    return percorso if os.path.isfile(percorso) else (shutil.which("mediamtx") or percorso)


def yaml_str(s):
    # Una stringa JSON e' una stringa YAML valida tra doppi apici.
    return json.dumps(str(s), ensure_ascii=False)


def percorso_slash(p):
    return p.replace("\\", "/")


def path_camera(cam):
    return "live/" + cam["id"]


def path_web(cam):
    return "web/" + cam["id"]


# ------------------------------------------------------------------ MediaMTX

class GestoreMediaMTX:
    def __init__(self):
        self.proc = None
        self.log = collections.deque(maxlen=300)
        self.lock = threading.Lock()
        self.errore = None

    def scrivi_config(self, cfg, ffmpeg):
        os.makedirs(DATI, exist_ok=True)
        os.makedirs(CARTELLA_REG, exist_ok=True)
        # Annuncia gli IP della LAN come host WebRTC: cosi' un iPad o un telefono
        # su un IP diverso dal server riceve comunque il video (candidati ICE giusti).
        ip_lan = scanner.ip_locali()
        righe = [
            "# Generato da Mevo Regia: le modifiche manuali vengono sovrascritte.",
            "logLevel: info",
            "api: true",
            "apiAddress: 127.0.0.1:9997",
            "metrics: false",
            "playback: false",
            "rtsp: true",
            "rtspAddress: :%d" % PORTA_RTSP,
            "rtspTransports: [tcp]",
            "rtmp: true",
            "rtmpAddress: :%d" % PORTA_RTMP,
            "hls: false",
            "webrtc: true",
            "webrtcAddress: :%d" % PORTA_WEBRTC,
            "webrtcAllowOrigins: ['*']",
            "webrtcLocalUDPAddress: :%d" % PORTA_WEBRTC_UDP,
            # false: non mettere tra i candidati ICE gli IP di TUTTE le interfacce (VPN come
            # Tailscale, Docker, ecc.): dai telecomandi in LAN non sono raggiungibili e fanno
            # fallire/rallentare l'aggancio del video. Annunciamo solo gli IP LAN giusti sotto.
            "webrtcIPsFromInterfaces: false",
            "webrtcAdditionalHosts: [%s]" % ", ".join(yaml_str(ip) for ip in ip_lan),
            "srt: true",
            "srtAddress: :%d" % PORTA_SRT,
            "moq: false",
            "pathDefaults:",
            "  recordPath: %s" % yaml_str(percorso_slash(CARTELLA_REG) + "/%path/%Y-%m-%d_%H-%M-%S"),
            "  recordFormat: fmp4",
            "  recordSegmentDuration: 6h",
            "  recordDeleteAfter: 0s",
            "paths:",
        ]
        for cam in cfg["camere"]:
            righe.append("  %s:" % path_camera(cam))
            if cam.get("modo") == "prelievo" and cam.get("url_prelievo"):
                righe.append("    source: %s" % yaml_str(cam["url_prelievo"]))
            else:
                righe.append("    source: publisher")
            if ffmpeg and (cfg.get("audio_per_browser") or cfg.get("transcodifica_video")):
                righe.append("    runOnAvailable: %s" % yaml_str(self._comando_web(cam, cfg, ffmpeg)))
                righe.append("    runOnAvailableRestart: true")
            righe.append("  %s:" % path_web(cam))
            righe.append("    source: publisher")
        righe += [
            "  program:",
            "    source: publisher",
            "  all_others:",
        ]
        with open(FILE_MEDIAMTX, "w", encoding="utf-8") as f:
            f.write("\n".join(righe) + "\n")

    def _comando_web(self, cam, cfg, ffmpeg):
        """Ricodifica per il browser: audio AAC -> Opus (WebRTC non supporta AAC)."""
        if cfg.get("transcodifica_video"):
            if SISTEMA == "Darwin":
                video = "-c:v h264_videotoolbox -realtime 1 -b:v 6M -g 60 -bf 0"
            else:
                video = "-c:v libx264 -preset veryfast -tune zerolatency -b:v 6M -g 60 -bf 0"
        else:
            video = "-c:v copy"
        audio = "-c:a libopus -b:a 128k -ar 48000 -ac 2" if cfg.get("audio_per_browser") else "-an"
        return ('"%s" -hide_banner -loglevel error -rtsp_transport tcp -i rtsp://127.0.0.1:%d/%s '
                "-map 0:v:0 -map 0:a:0? %s %s -f rtsp -rtsp_transport tcp rtsp://127.0.0.1:%d/%s"
                % (percorso_slash(ffmpeg), PORTA_RTSP, path_camera(cam), video, audio, PORTA_RTSP, path_web(cam)))

    def avvia(self):
        with self.lock:
            if self.proc and self.proc.poll() is None:
                return
            binario = trova_mediamtx()
            if not os.path.isfile(binario):
                self.errore = "MediaMTX non trovato in %s" % binario
                self.log.append(self.errore)
                return
            if SISTEMA != "Windows":
                try:
                    os.chmod(binario, 0o755)
                except OSError:
                    pass
            self.errore = None
            self.proc = subprocess.Popen(
                [binario, FILE_MEDIAMTX], cwd=DATI,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL, text=True, errors="replace", bufsize=1,
            )
            threading.Thread(target=self._leggi_log, args=(self.proc,), daemon=True).start()

    def _leggi_log(self, proc):
        for riga in proc.stdout:
            self.log.append(riga.rstrip())
        self.log.append("[MediaMTX terminato con codice %s]" % proc.wait())

    def ferma(self):
        with self.lock:
            if self.proc and self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(5)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
            self.proc = None

    def riavvia(self):
        self.ferma()
        time.sleep(0.5)
        self.avvia()

    def attivo(self):
        return bool(self.proc and self.proc.poll() is None)

    def api(self, metodo, percorso, corpo=None, timeout=2):
        dati = json.dumps(corpo).encode() if corpo is not None else None
        req = urllib.request.Request(API_MEDIAMTX + percorso, data=dati, method=metodo)
        if dati is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                testo = r.read().decode() or "{}"
                return r.status, json.loads(testo)
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read().decode() or "{}")
            except ValueError:
                return e.code, {}
        except (OSError, ValueError) as e:
            return 0, {"errore": str(e)}


# ------------------------------------------------------------------ diretta

class GestoreDiretta:
    def __init__(self):
        self.proc = None
        self.inizio = None
        self.log = collections.deque(maxlen=100)
        self.destinazione = ""
        self.errore = None

    def avvia(self, cfg, ffmpeg):
        if self.attiva():
            return True, "gia' in diretta"
        if not ffmpeg:
            return False, "Per la diretta serve ffmpeg (su Mac: brew install ffmpeg)."
        d = cfg.get("diretta", {})
        url = (d.get("url") or "").strip()
        if not url:
            return False, "Imposta l'indirizzo di destinazione nella scheda Uscite."
        chiave = (d.get("chiave") or "").strip()
        dest = url.rstrip("/") + "/" + chiave if chiave else url
        u = cfg.get("uscita", {})
        fps = int(u.get("fps", 30))
        kbps = int(u.get("bitrate_kbps", 6000))
        if SISTEMA == "Darwin":
            video = ["-c:v", "h264_videotoolbox", "-realtime", "1", "-profile:v", "high"]
        else:
            video = ["-c:v", "libx264", "-preset", "veryfast", "-tune", "zerolatency", "-profile:v", "high"]
        video += ["-b:v", "%dk" % kbps, "-maxrate", "%dk" % kbps, "-bufsize", "%dk" % (kbps * 2),
                  "-g", str(fps * 2), "-pix_fmt", "yuv420p", "-r", str(fps)]
        formato = "flv" if dest.startswith("rtmp") else ("mpegts" if dest.startswith("srt") else "flv")
        cmd = [ffmpeg, "-hide_banner", "-loglevel", "warning", "-rtsp_transport", "tcp",
               "-i", "rtsp://127.0.0.1:%d/program" % PORTA_RTSP,
               "-map", "0:v:0", "-map", "0:a:0?"] + video + [
               "-af", "aresample=async=1:first_pts=0",
               "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-ac", "2", "-f", formato, dest]
        self.log.clear()
        self.errore = None
        self.proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                     stdin=subprocess.DEVNULL, text=True, errors="replace")
        self.inizio = time.time()
        self.destinazione = url
        threading.Thread(target=self._leggi_log, args=(self.proc,), daemon=True).start()
        return True, "avviata"

    def _leggi_log(self, proc):
        for riga in proc.stderr:
            self.log.append(riga.rstrip())
        codice = proc.wait()
        if self.proc is proc:  # si e' fermata da sola, non con il pulsante
            ultimo = self.log[-1] if self.log else ""
            self.errore = "La diretta si e' fermata (codice %s). %s" % (codice, ultimo)

    def ferma(self):
        p = self.proc
        self.proc = None
        if p and p.poll() is None:
            try:
                p.stdin and p.stdin.close()
            except OSError:
                pass
            p.terminate()
            try:
                p.wait(5)
            except subprocess.TimeoutExpired:
                p.kill()
        self.inizio = None

    def attiva(self):
        return bool(self.proc and self.proc.poll() is None)

    def stato(self):
        return {
            "attiva": self.attiva(),
            "da_secondi": round(time.time() - self.inizio) if self.attiva() and self.inizio else 0,
            "destinazione": self.destinazione,
            "errore": self.errore,
            "log": list(self.log)[-8:],
        }


# ------------------------------------------------------------------ motore (Chrome che produce il programma)

def trova_browser():
    """Chrome/Chromium/Edge/Brave da usare come motore che compone il programma."""
    if os.environ.get("MEVO_BROWSER") and os.path.isfile(os.environ["MEVO_BROWSER"]):
        return os.environ["MEVO_BROWSER"]
    if SISTEMA == "Darwin":
        cand = [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
        ]
    elif SISTEMA == "Windows":
        pf = [os.environ.get("ProgramFiles", r"C:\Program Files"),
              os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
              os.environ.get("LOCALAPPDATA", "")]
        cand = [os.path.join(p, r"Google\Chrome\Application\chrome.exe") for p in pf if p]
        cand += [os.path.join(p, r"Microsoft\Edge\Application\msedge.exe") for p in pf if p]
    else:
        cand = []
        for nome in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "brave-browser", "microsoft-edge"):
            trovato = shutil.which(nome)
            if trovato:
                cand.append(trovato)
    for c in cand:
        if c and os.path.isfile(c):
            return c
    return None


class GestoreMotore:
    """Avvia e mantiene aperto il browser che fa da motore (compone e manda il programma)."""
    def __init__(self, porta, headless=False):
        self.porta = porta
        self.headless = headless
        self.browser = trova_browser()
        self.proc = None
        self.attivo = True
        self.errore = None if self.browser else "Nessun browser (Chrome/Chromium) trovato per il motore."
        self.profilo = os.path.join(DATI, "profilo-motore")

    def avvia(self):
        if not self.browser:
            return
        threading.Thread(target=self._mantieni, daemon=True).start()

    def _args(self):
        url = "http://127.0.0.1:%d/?engine=1" % self.porta
        a = [self.browser,
             "--autoplay-policy=no-user-gesture-required",
             "--no-first-run", "--no-default-browser-check",
             "--user-data-dir=" + self.profilo,
             "--disable-background-timer-throttling",
             "--disable-backgrounding-occluded-windows",
             "--disable-renderer-backgrounding"]
        if self.headless:
            a += ["--headless=new", "--disable-gpu", "--use-gl=angle", "--use-angle=swiftshader", url]
        else:
            a += ["--app=" + url, "--window-size=1280,720"]
        return a

    def _mantieni(self):
        while self.attivo:
            try:
                self.proc = subprocess.Popen(self._args(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError as e:
                self.errore = str(e)
                return
            self.proc.wait()
            if not self.attivo:
                return
            time.sleep(2)  # si e' chiuso da solo: riapri

    def ferma(self):
        self.attivo = False
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.terminate()
                self.proc.wait(5)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    self.proc.kill()
                except OSError:
                    pass


# ------------------------------------------------------------------ stato applicazione

class App:
    def __init__(self, porta=8080, motore=False, motore_headless=False):
        self.porta = porta
        self.cfg = leggi_config()
        self.ffmpeg = trova_ffmpeg()
        self.motore = GestoreMotore(porta, motore_headless) if motore else None
        self.aggiornatore = None  # impostato in main()
        self.mtx = GestoreMediaMTX()
        self.diretta = GestoreDiretta()
        self.scansione = scanner.Scansione(os.path.join(DATI, "scansioni"))
        self.registrazione = {"programma": False, "iso": False, "da": None}
        self.campioni = {}
        self.ip = []
        self.ip_aggiornati = 0
        # Regista attivo: il dispositivo che sta mandando il programma. Gli altri guardano.
        self.regia = {"id": None, "nome": "", "visto": 0}
        self.lock_regia = threading.Lock()
        # Stato della regia (show): vive nel motore, eseguito dal Mac, comandato da tutti.
        self.show = {"preview": None, "program": None, "trans": None, "durata": 500,
                     "crop": {}, "audio": {"segue": True, "master": 1.0, "canali": {}},
                     # Scene: combinazioni salvate (camera + inquadratura), richiamabili con un tocco.
                     "scene": [],
                     # Grafiche sovrimpresse sul programma (disegnate dal motore).
                     "grafica": {"lower": {"visibile": False, "riga1": "", "riga2": ""},
                                 "logo": {"visibile": False, "testo": ""},
                                 "countdown": {"visibile": False, "fine": 0},
                                 "cartello": {"visibile": False, "testo": ""}},
                     # Regista automatico: stacchi automatici + note a tempo (overlay/grafiche).
                     "auto": {"attivo": False, "modo": "tempo", "intervallo": 8, "note": "", "inizio": 0}}
        self.show_seq = 0
        self.lock_show = threading.Lock()
        self._riconcilia_show()

    SCADENZA_REGIA = 6.0  # secondi senza heartbeat prima di liberare il posto

    def tocca_regia(self, mio_id, mio_nome, attivo, prendi):
        """Heartbeat del regista. Ritorna chi comanda adesso."""
        with self.lock_regia:
            ora = time.time()
            r = self.regia
            scaduto = (ora - r["visto"]) > self.SCADENZA_REGIA
            if r["id"] in (None, mio_id) or scaduto or prendi:
                if attivo or prendi:
                    self.regia = {"id": mio_id, "nome": mio_nome or "regia", "visto": ora}
                elif r["id"] == mio_id:
                    self.regia = {"id": None, "nome": "", "visto": 0}
            elif r["id"] == mio_id and attivo:
                r["visto"] = ora
            r = self.regia
            return {
                "direttore_id": r["id"],
                "direttore_nome": r["nome"],
                "sono_io": r["id"] == mio_id and r["id"] is not None,
                "occupata_da_altri": bool(r["id"]) and r["id"] != mio_id,
            }

    def avvia(self):
        self.mtx.scrivi_config(self.cfg, self.ffmpeg)
        self.mtx.avvia()
        if self.motore:
            # Aspetta che MediaMTX sia su, poi apri il browser-motore.
            threading.Timer(2.5, self.motore.avvia).start()

    def ip_locali(self):
        if time.time() - self.ip_aggiornati > 30:
            self.ip = scanner.ip_locali()
            self.ip_aggiornati = time.time()
        return self.ip

    def stato(self, regia=None):
        codice, dati = self.mtx.api("GET", "/v3/paths/list?itemsPerPage=200")
        percorsi = {p.get("name"): p for p in (dati.get("items") or [])} if codice == 200 else {}
        ora = time.time()
        camere = []
        for cam in self.cfg["camere"]:
            p = percorsi.get(path_camera(cam), {})
            w = percorsi.get(path_web(cam), {})
            ricevuti = _byte_ricevuti(p)
            prec = self.campioni.get(cam["id"])
            kbps = prec[2] if prec else 0
            if prec and ora - prec[0] >= 0.8 and ricevuti >= prec[1]:
                kbps = int((ricevuti - prec[1]) * 8 / 1000 / (ora - prec[0]))
                self.campioni[cam["id"]] = (ora, ricevuti, kbps)
            elif not prec or ricevuti < prec[1]:
                self.campioni[cam["id"]] = (ora, ricevuti, 0)
            camere.append({
                "id": cam["id"],
                "pronta": _pronto(p),
                "tracce": _tracce(p),
                "kbps": kbps if _pronto(p) else 0,
                "sorgente": (p.get("source") or {}).get("type"),
                "web_pronta": _pronto(w),
                "tracce_web": _tracce(w),
                "lettori": len(p.get("readers") or []),
                "in_registrazione": bool(p.get("recording")),
            })
        prog = percorsi.get("program", {})
        reg = dict(self.registrazione)
        reg["da_secondi"] = round(ora - reg["da"]) if reg.get("da") else 0
        reg.pop("da", None)
        return {
            "versione": VERSIONE,
            "avvio": AVVIO,
            "sistema": "%s %s" % (SISTEMA, platform.machine()),
            "ip": self.ip_locali(),
            "porte": {"rtmp": PORTA_RTMP, "srt": PORTA_SRT, "webrtc": PORTA_WEBRTC, "rtsp": PORTA_RTSP},
            "mediamtx": {"attivo": self.mtx.attivo(), "api": codice == 200, "errore": self.mtx.errore},
            "ffmpeg": self.ffmpeg,
            "camere": camere,
            "programma": {"pronto": _pronto(prog), "tracce": _tracce(prog), "in_registrazione": bool(prog.get("recording")),
                          "audio": any("opus" in t.lower() or "aac" in t.lower() or "mpeg-4 audio" in t.lower() for t in _tracce(prog))},
            "motore": None if not self.motore else {
                "attivo": bool(self.motore.proc and self.motore.proc.poll() is None),
                "browser": os.path.basename(self.motore.browser) if self.motore.browser else None,
                "errore": self.motore.errore,
            },
            "registrazione": reg,
            "diretta": self.diretta.stato(),
            "scansione": {"stato": self.scansione.stato, "progresso": self.scansione.progresso},
            "aggiornamenti": (self.aggiornatore.stato if self.aggiornatore else None),
            "regia": regia or {"direttore_id": self.regia["id"], "direttore_nome": self.regia["nome"],
                               "sono_io": False, "occupata_da_altri": bool(self.regia["id"])},
        }

    def imposta_registrazione(self, programma, iso):
        errori = []
        for nome, attiva in [("program", programma)] + [(path_camera(c), iso) for c in self.cfg["camere"]]:
            codice, dati = self.mtx.api("PATCH", "/v3/config/paths/patch/" + nome, {"record": bool(attiva)})
            if codice != 200:
                errori.append("%s: %s" % (nome, dati.get("error") or dati.get("errore") or codice))
        attiva = programma or iso
        if attiva and not self.registrazione.get("da"):
            self.registrazione["da"] = time.time()
        if not attiva:
            self.registrazione["da"] = None
        self.registrazione["programma"] = bool(programma)
        self.registrazione["iso"] = bool(iso)
        self.show_tocca()
        return errori

    # ---------------------------------------------------------- stato regia (show)
    # Lo stato della regia vive qui, nel motore. Il Mac (Chrome invisibile) lo esegue
    # e produce il programma; qualsiasi dispositivo lo legge e manda comandi.

    def _ids_camere(self):
        return [c["id"] for c in self.cfg["camere"]]

    def _riconcilia_show(self):
        ids = self._ids_camere()
        s = self.show
        # chiavi aggiunte dopo (robustezza se lo stato viene da una versione precedente)
        s.setdefault("scene", [])
        s.setdefault("grafica", {"lower": {"visibile": False, "riga1": "", "riga2": ""},
                                 "logo": {"visibile": False, "testo": ""},
                                 "countdown": {"visibile": False, "fine": 0},
                                 "cartello": {"visibile": False, "testo": ""}})
        s.setdefault("auto", {"attivo": False, "modo": "tempo", "intervallo": 8})
        s["auto"].setdefault("note", "")
        s["auto"].setdefault("inizio", 0)
        if s["program"] not in ids:
            s["program"] = ids[0] if ids else None
        if s["preview"] not in ids:
            s["preview"] = (ids[1] if len(ids) > 1 else (ids[0] if ids else None))
        if s["trans"] and s["trans"]["to"] not in ids:
            s["trans"] = None
        for cid in ids:
            s["crop"].setdefault(cid, {"zoom": 1.0, "x": 0.5, "y": 0.5})
            s["audio"]["canali"].setdefault(cid, {"fader": 1.0, "muto": False})
        for d in (s["crop"], s["audio"]["canali"]):
            for cid in list(d):
                if cid not in ids:
                    del d[cid]

    def _finalizza_trans(self):
        s = self.show
        t = s["trans"]
        if t and (time.time() - t["t0"]) * 1000 >= t["durata"]:
            vecchio = s["program"]
            s["program"] = t["to"]
            s["preview"] = vecchio
            s["trans"] = None

    def show_tocca(self):
        with self.lock_show:
            self.show_seq += 1

    def show_stato(self):
        with self.lock_show:
            self._riconcilia_show()
            self._finalizza_trans()
            return self.show_stato_nolock()

    def show_comando(self, op, p):
        with self.lock_show:
            self._riconcilia_show()
            self._finalizza_trans()
            s = self.show
            ids = self._ids_camere()
            if op == "preview" and p.get("cam") in ids:
                s["preview"] = p["cam"]
            elif op == "cut":
                s["program"], s["preview"] = s["preview"], s["program"]
                s["trans"] = None
            elif op == "auto":
                if s["preview"] != s["program"] and not s["trans"]:
                    dur = int(p.get("durata") or s["durata"])
                    s["trans"] = {"to": s["preview"], "durata": max(100, min(5000, dur)), "t0": time.time()}
            elif op == "take" and p.get("cam") in ids:
                # stacco diretto su una camera (anteprima + taglio in un colpo)
                if not p.get("auto"):
                    s["auto"]["attivo"] = False  # un tocco manuale ferma l'auto-regia
                s["preview"] = p["cam"]
                if p["cam"] != s["program"]:
                    s["program"], s["preview"] = p["cam"], s["program"]
                s["trans"] = None
            elif op == "durata":
                s["durata"] = max(100, min(5000, int(p.get("durata") or 500)))
            elif op == "crop" and p.get("cam") in ids:
                c = s["crop"].setdefault(p["cam"], {"zoom": 1.0, "x": 0.5, "y": 0.5})
                if "zoom" in p: c["zoom"] = max(1.0, min(3.0, float(p["zoom"])))
                if "x" in p: c["x"] = max(0.0, min(1.0, float(p["x"])))
                if "y" in p: c["y"] = max(0.0, min(1.0, float(p["y"])))
            elif op == "audio":
                if "segue" in p: s["audio"]["segue"] = bool(p["segue"])
                if "master" in p: s["audio"]["master"] = max(0.0, min(1.5, float(p["master"])))
                if p.get("cam") in ids:
                    ch = s["audio"]["canali"].setdefault(p["cam"], {"fader": 1.0, "muto": False})
                    if "fader" in p: ch["fader"] = max(0.0, min(1.5, float(p["fader"])))
                    if "muto" in p: ch["muto"] = bool(p["muto"])
            elif op == "scene_salva":
                cam = s["program"]
                if cam:
                    nuovo = max([sc.get("id", 0) for sc in s["scene"]] or [0]) + 1
                    nome = (str(p.get("nome") or "")[:40]).strip() or ("Scena %d" % nuovo)
                    s["scene"].append({"id": nuovo, "nome": nome, "cam": cam,
                                       "crop": dict(s["crop"].get(cam, {"zoom": 1.0, "x": 0.5, "y": 0.5}))})
            elif op == "scene_applica":
                sc = next((x for x in s["scene"] if x.get("id") == p.get("id")), None)
                if sc and sc["cam"] in ids:
                    s["auto"]["attivo"] = False
                    s["crop"][sc["cam"]] = dict(sc.get("crop") or {"zoom": 1.0, "x": 0.5, "y": 0.5})
                    s["preview"] = s["program"]
                    s["program"] = sc["cam"]
                    s["trans"] = None
            elif op == "scene_rinomina":
                sc = next((x for x in s["scene"] if x.get("id") == p.get("id")), None)
                if sc and p.get("nome") is not None:
                    sc["nome"] = str(p["nome"])[:40]
            elif op == "scene_elimina":
                s["scene"] = [x for x in s["scene"] if x.get("id") != p.get("id")]
            elif op == "grafica":
                sez = p.get("sezione")
                if sez in s["grafica"]:
                    g = s["grafica"][sez]
                    for k in ("visibile", "riga1", "riga2", "testo", "fine"):
                        if k in p:
                            g[k] = bool(p[k]) if k == "visibile" else (int(p[k]) if k == "fine" else str(p[k])[:120])
            elif op == "autoregia":
                a = s["auto"]
                if "attivo" in p:
                    nuovo = bool(p["attivo"])
                    if nuovo and not a.get("attivo"):
                        a["inizio"] = int(time.time())  # inizio puntata: i tempi delle note partono da qui
                    elif not nuovo:
                        a["inizio"] = 0
                    a["attivo"] = nuovo
                if "modo" in p and p["modo"] in ("tempo", "audio"): a["modo"] = p["modo"]
                if "intervallo" in p: a["intervallo"] = max(2, min(120, int(p["intervallo"])))
                if "note" in p: a["note"] = str(p["note"])[:4000]
            self.show_seq += 1
            return self.show_stato_nolock()

    def show_stato_nolock(self):
        s = self.show
        return {"seq": self.show_seq, "camere": self._ids_camere(), "preview": s["preview"],
                "program": s["program"], "trans": s["trans"], "durata": s["durata"],
                "crop": s["crop"], "audio": s["audio"],
                "scene": s["scene"], "grafica": s["grafica"], "auto": s["auto"]}

    # --- Impostazioni camera (esposizione, colore, audio...). Pronte da inviare
    #     via il protocollo nativo delle Mevo, che e' ancora in sviluppo: per ora
    #     si memorizzano le scelte (condivise) e si applicheranno appena sbloccato. ---
    MOTIVO_PROTO = "Le camere non sono ancora pilotabili dal nostro protocollo (sblocco in corso): le impostazioni sono salvate e verranno inviate appena pronto."

    def _file_cam_settings(self):
        return os.path.join(DATI, "camera-settings.json")

    def carica_camera_settings(self):
        try:
            with open(self._file_cam_settings(), encoding="utf-8") as f:
                d = json.load(f)
                return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def _salva_camera_settings(self, d):
        try:
            os.makedirs(DATI, exist_ok=True)
            with open(self._file_cam_settings(), "w", encoding="utf-8") as f:
                json.dump(d, f, indent=2, ensure_ascii=False)
        except OSError:
            pass

    def camera_stato_settings(self):
        return {"collegata": False, "motivo": self.MOTIVO_PROTO,
                "impostazioni": self.carica_camera_settings()}

    def camera_imposta(self, cam, impostazioni):
        if not cam:
            return {"ok": False, "errore": "camera mancante"}
        store = self.carica_camera_settings()
        d = store.setdefault(cam, {})
        if isinstance(impostazioni, dict):
            for k, v in impostazioni.items():
                d[str(k)] = v
        self._salva_camera_settings(store)
        # Qui, appena il protocollo nativo e' pronto: invia set_settings alla camera.
        return {"ok": True, "applicato": False, "motivo": self.MOTIVO_PROTO,
                "cam": cam, "impostazioni": d}

    def aggiorna_config(self, nuova):
        vecchia = self.cfg
        cfg = leggi_config()
        for chiave in ("camere", "uscita", "diretta", "audio_per_browser", "transcodifica_video"):
            if chiave in nuova:
                cfg[chiave] = nuova[chiave]
        visti = set()
        for i, cam in enumerate(cfg["camere"]):
            cid = "".join(ch for ch in str(cam.get("id") or "") if ch.isalnum()) or "cam%d" % (i + 1)
            while cid in visti:
                cid += "x"
            visti.add(cid)
            cam["id"] = cid
            cam.setdefault("nome", cid)
            cam.setdefault("modo", "invio")
            cam.setdefault("ip", "")
            cam.setdefault("url_prelievo", "")
        salva_config(cfg)
        self.cfg = cfg
        cambia_media = (json.dumps(vecchia["camere"], sort_keys=True) != json.dumps(cfg["camere"], sort_keys=True)
                        or vecchia.get("audio_per_browser") != cfg.get("audio_per_browser")
                        or vecchia.get("transcodifica_video") != cfg.get("transcodifica_video"))
        with self.lock_show:
            self._riconcilia_show()
            self.show_seq += 1
        if cambia_media:
            self.mtx.scrivi_config(cfg, self.ffmpeg)
            self.mtx.riavvia()
            self.registrazione.update({"programma": False, "iso": False, "da": None})
        return cambia_media

    def elenco_registrazioni(self):
        voci = []
        for radice, _, file in os.walk(CARTELLA_REG):
            for nome in file:
                pieno = os.path.join(radice, nome)
                try:
                    st = os.stat(pieno)
                except OSError:
                    continue
                voci.append({
                    "file": percorso_slash(os.path.relpath(pieno, CARTELLA_REG)),
                    "mb": round(st.st_size / 1e6, 1),
                    "data": time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime)),
                    "mtime": st.st_mtime,
                })
        voci.sort(key=lambda v: v["mtime"], reverse=True)
        return voci[:200]

    def chiudi(self):
        if self.motore:
            self.motore.ferma()
        self.diretta.ferma()
        self.mtx.ferma()


def _tracce(p):
    """Codec delle tracce, con risoluzione o canali se MediaMTX li fornisce (campo tracks2)."""
    out = []
    for t in p.get("tracks2") or []:
        codec = t.get("codec", "?")
        prop = t.get("codecProps") or {}
        if prop.get("width"):
            codec += " %sx%s" % (prop["width"], prop.get("height"))
        elif prop.get("channelCount"):
            codec += " %sch" % prop["channelCount"]
        out.append(codec)
    if out:
        return out
    return [t if isinstance(t, str) else (t.get("codec") or json.dumps(t)) for t in p.get("tracks") or []]


def _pronto(p):
    return bool(p.get("available", p.get("ready")))


def _byte_ricevuti(p):
    return p.get("inboundBytes", p.get("bytesReceived")) or 0


APP = None


# ------------------------------------------------------------------ HTTP

class Gestore(BaseHTTPRequestHandler):
    server_version = "MevoRegia/" + VERSIONE

    def log_message(self, fmt, *args):  # meno rumore nel terminale
        if os.environ.get("MEVO_DEBUG"):
            sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _json(self, codice, dati):
        corpo = json.dumps(dati, ensure_ascii=False).encode("utf-8")
        self.send_response(codice)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(corpo)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(corpo)

    def _corpo(self):
        lung = int(self.headers.get("Content-Length") or 0)
        if not lung:
            return {}
        try:
            return json.loads(self.rfile.read(lung).decode("utf-8"))
        except ValueError:
            return {}

    def _file(self, percorso, scarica_come=None):
        try:
            with open(percorso, "rb") as f:
                dati = f.read()
        except OSError:
            return self._json(404, {"errore": "non trovato"})
        tipo = mimetypes.guess_type(percorso)[0] or "application/octet-stream"
        if percorso.endswith(".js"):
            tipo = "text/javascript"
        self.send_response(200)
        self.send_header("Content-Type", tipo + ("; charset=utf-8" if tipo.startswith("text/") else ""))
        self.send_header("Content-Length", str(len(dati)))
        self.send_header("Cache-Control", "no-cache")
        if scarica_come:
            self.send_header("Content-Disposition", 'attachment; filename="%s"' % scarica_come)
        self.end_headers()
        self.wfile.write(dati)

    def do_GET(self):
        url = urllib.parse.urlparse(self.path)
        p = url.path
        if p == "/api/stato":
            q = urllib.parse.parse_qs(url.query)
            mio_id = (q.get("me") or [""])[0]
            regia = None
            if mio_id:
                regia = APP.tocca_regia(mio_id, (q.get("nome") or [""])[0],
                                        (q.get("attivo") or ["0"])[0] == "1",
                                        (q.get("prendi") or ["0"])[0] == "1")
            return self._json(200, APP.stato(regia))
        if p == "/api/show":
            return self._json(200, APP.show_stato())
        if p == "/api/config":
            return self._json(200, APP.cfg)
        if p == "/api/camera-settings":
            return self._json(200, APP.camera_stato_settings())
        if p == "/api/scansione":
            return self._json(200, APP.scansione.riepilogo())
        if p == "/api/scansione/report":
            r = APP.scansione.riepilogo()
            if not r["file_report"]:
                return self._json(404, {"errore": "nessun report"})
            return self._file(os.path.join(DATI, "scansioni", r["file_report"]), r["file_report"])
        if p == "/api/registrazioni":
            return self._json(200, {"cartella": CARTELLA_REG, "file": APP.elenco_registrazioni()})
        if p == "/api/log":
            return self._json(200, {"mediamtx": list(APP.mtx.log)[-80:], "diretta": list(APP.diretta.log)})
        if p.startswith("/registrazioni/"):
            rel = urllib.parse.unquote(p[len("/registrazioni/"):])
            pieno = os.path.realpath(os.path.join(CARTELLA_REG, rel))
            if not pieno.startswith(os.path.realpath(CARTELLA_REG) + os.sep):
                return self._json(403, {"errore": "percorso non valido"})
            return self._file(pieno, os.path.basename(pieno))
        if p in ("/", ""):
            p = "/index.html"
        pieno = os.path.realpath(os.path.join(STATIC, p.lstrip("/")))
        if not pieno.startswith(os.path.realpath(STATIC) + os.sep):
            return self._json(403, {"errore": "percorso non valido"})
        return self._file(pieno)

    def do_POST(self):
        p = urllib.parse.urlparse(self.path).path
        corpo = self._corpo()
        if p == "/api/show":
            return self._json(200, APP.show_comando(corpo.get("op", ""), corpo))
        if p == "/api/config":
            riavviato = APP.aggiorna_config(corpo)
            return self._json(200, {"ok": True, "media_riavviato": riavviato, "config": APP.cfg})
        if p == "/api/camera-settings":
            return self._json(200, APP.camera_imposta(corpo.get("cam", ""), corpo.get("impostazioni", {})))
        if p == "/api/registrazione":
            errori = APP.imposta_registrazione(bool(corpo.get("programma")), bool(corpo.get("iso")))
            return self._json(200 if not errori else 500, {"ok": not errori, "errori": errori})
        if p == "/api/diretta":
            if corpo.get("attiva"):
                ok, msg = APP.diretta.avvia(APP.cfg, APP.ffmpeg)
            else:
                APP.diretta.ferma()
                ok, msg = True, "fermata"
            return self._json(200 if ok else 400, {"ok": ok, "messaggio": msg})
        if p == "/api/scansione":
            ip = [x.strip() for x in corpo.get("ip_camere", []) if x.strip()]
            ok = APP.scansione.avvia(ip, bool(corpo.get("approfondita")))
            return self._json(200 if ok else 409, {"ok": ok})
        if p == "/api/apri-registrazioni":
            os.makedirs(CARTELLA_REG, exist_ok=True)
            cmd = {"Darwin": ["open"], "Windows": ["explorer"]}.get(SISTEMA, ["xdg-open"])
            try:
                subprocess.Popen(cmd + [CARTELLA_REG])
            except OSError as e:
                return self._json(500, {"ok": False, "errore": str(e)})
            return self._json(200, {"ok": True})
        if p == "/api/riavvia-media":
            APP.mtx.scrivi_config(APP.cfg, APP.ffmpeg)
            APP.mtx.riavvia()
            return self._json(200, {"ok": True})
        if p == "/api/aggiorna":
            if not APP.aggiornatore:
                return self._json(400, {"ok": False, "errore": "auto-aggiornamento non configurato"})
            threading.Thread(target=lambda: APP.aggiornatore.controlla(applica=True), daemon=True).start()
            return self._json(200, {"ok": True})
        return self._json(404, {"errore": "sconosciuto"})


def alza_limite_file():
    if SISTEMA == "Windows":
        return
    try:
        import resource
        morbido, duro = resource.getrlimit(resource.RLIMIT_NOFILE)
        obiettivo = 4096 if duro == resource.RLIM_INFINITY else min(4096, duro)
        if morbido < obiettivo:
            resource.setrlimit(resource.RLIMIT_NOFILE, (obiettivo, duro))
    except (ImportError, ValueError, OSError):
        pass


def main():
    global APP
    parser = argparse.ArgumentParser(description="Mevo Regia")
    parser.add_argument("--porta", type=int, default=int(os.environ.get("MEVO_PORTA", "8080")))
    parser.add_argument("--senza-browser", action="store_true", help="non aprire il browser all'avvio")
    parser.add_argument("--motore", action="store_true", help="questo computer e' il motore: apre il Chrome che produce il programma")
    parser.add_argument("--motore-headless", action="store_true", help="motore con Chrome invisibile (su alcuni sistemi perde l'audio)")
    parser.add_argument("--senza-motore", action="store_true", help="non aprire il browser-motore (lo apri a mano su ?engine=1)")
    args = parser.parse_args()

    motore = (args.motore or args.motore_headless or os.environ.get("MEVO_MOTORE") == "1") and not args.senza_motore

    alza_limite_file()
    APP = App(porta=args.porta, motore=motore, motore_headless=args.motore_headless)
    APP.avvia()

    server = ThreadingHTTPServer(("0.0.0.0", args.porta), Gestore)
    server.daemon_threads = True

    def riavvia():
        # Applica il codice aggiornato: chiude tutto e ri-esegue questo server.
        print("\nRiavvio per aggiornamento...")
        try:
            APP.chiudi()
        except Exception:  # noqa: BLE001
            pass
        try:
            server.server_close()
        except OSError:
            pass
        script = os.path.join(BASE, "server.py")
        argv = [sys.executable, script] + sys.argv[1:]
        if os.name == "nt":
            # Su Windows os.execv concatena gli argomenti in un'unica stringa di comando e sbaglia
            # i percorsi con spazi (es. "C:\\Users\\Luca PC's\\..."): il nuovo processo riceve un
            # argomento spezzato e non parte. subprocess cita bene ogni argomento; socket e MediaMTX
            # sono gia' chiusi sopra, quindi niente conflitto di porte. os._exit perche' siamo in un
            # thread (del Timer dell'aggiornatore): sys.exit non terminerebbe il processo.
            subprocess.Popen(argv)
            os._exit(0)
        else:
            os.execv(sys.executable, argv)

    APP.aggiornatore = aggiornatore.Aggiornatore(riavvia)
    APP.aggiornatore.avvia()

    def chiudi(*_):
        print("\nChiusura in corso...")
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, chiudi)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, chiudi)

    print("=" * 60)
    print(" Mevo Regia %s" % VERSIONE)
    print(" Apri nel browser:  http://localhost:%d" % args.porta)
    for ip in APP.ip_locali():
        print("   dalla rete:      http://%s:%d" % (ip, args.porta))
    print(" ffmpeg: %s" % (APP.ffmpeg or "NON TROVATO (niente audio nel browser e niente diretta)"))
    if motore:
        print(" Motore: %s" % (APP.motore.browser or ("NON TROVATO: " + (APP.motore.errore or ""))))
    print(" Per chiudere: Ctrl+C in questa finestra")
    print("=" * 60)
    if not args.senza_browser and not motore:
        threading.Timer(1.0, lambda: webbrowser.open("http://localhost:%d" % args.porta)).start()
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        APP.chiudi()
        server.server_close()


if __name__ == "__main__":
    main()
