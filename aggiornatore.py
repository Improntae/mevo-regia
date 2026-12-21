"""Auto-aggiornamento di Mevo Regia da un repo GitHub.

Il repo contiene solo il CODICE (server.py, scanner.py, static/, launcher, docs).
I binari (bin/: mediamtx, ffmpeg, python), la configurazione (dati/) e le
registrazioni NON stanno nel repo e non vengono toccati.

L'app controlla ogni tanto l'ultimo commit del repo; se e' cambiato, scarica il
tarball, sostituisce i file di codice e si riavvia da sola.
"""
import json
import os
import shutil
import ssl
import sys
import tarfile
import threading
import time
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
DATI = os.path.join(BASE, "dati")

# Cartelle/file che l'aggiornatore NON tocca mai (locali a questa macchina).
PROTETTI = {"bin", "dati", "registrazioni", "python", ".git"}
# Estensioni di codice che l'aggiornatore sostituisce dal repo.
# Estensioni dei file che l'aggiornamento copia. Oltre al codice servono gli asset
# (loghi SVG, immagini, font, favicon): shutil.copy2 è binary-safe, quindi vanno bene.
ESTENSIONI = (".py", ".js", ".css", ".html", ".md", ".command", ".sh", ".bat", ".json", ".plist", ".txt",
              ".svg", ".png", ".ico", ".webp", ".jpg", ".jpeg", ".gif", ".woff", ".woff2", ".ttf")

GITHUB_API = "https://api.github.com"
GITHUB_DL = "https://codeload.github.com"


def _ctx():
    return ssl.create_default_context()


def _get_json(url, token=None):
    req = urllib.request.Request(url, headers={"User-Agent": "mevo-regia", "Accept": "application/vnd.github+json"})
    if token:
        req.add_header("Authorization", "Bearer " + token)
    with urllib.request.urlopen(req, timeout=15, context=_ctx()) as r:
        return json.loads(r.read().decode())


class Aggiornatore:
    def __init__(self, riavvia):
        self.riavvia = riavvia  # funzione che ferma tutto e ri-esegue il server
        self.attivo = True
        self.stato = {"ultimo_controllo": 0, "sha_installato": self._sha_installato(),
                      "sha_remoto": None, "aggiornamento": False, "errore": None, "in_corso": False}

    # -------------------------------------------------- config (da dati/config.json)
    def _conf(self):
        try:
            with open(os.path.join(DATI, "config.json"), encoding="utf-8") as f:
                c = json.load(f).get("aggiornamenti", {})
        except (OSError, ValueError):
            c = {}
        # MEVO_AUTOUPDATE=0 disabilita l'auto-aggiornamento (utile in sviluppo, per non
        # sovrascrivere le modifiche locali non ancora pubblicate).
        attivo = c.get("attivo", True) and os.environ.get("MEVO_AUTOUPDATE") != "0"
        return {
            "repo": os.environ.get("MEVO_REPO") or c.get("repo") or REPO_PREDEFINITO,
            "branch": os.environ.get("MEVO_BRANCH") or c.get("branch") or "main",
            "attivo": attivo,
            "intervallo_min": int(c.get("intervallo_min", 30)),
            "token": os.environ.get("MEVO_GH_TOKEN") or c.get("token") or None,
        }

    def _file_sha(self):
        return os.path.join(DATI, "versione-installata.txt")

    def _sha_installato(self):
        try:
            with open(self._file_sha(), encoding="utf-8") as f:
                return f.read().strip() or None
        except OSError:
            return None

    # -------------------------------------------------- ciclo
    def avvia(self):
        threading.Thread(target=self._ciclo, daemon=True).start()

    def _ciclo(self):
        time.sleep(20)  # lascia partire il resto
        while self.attivo:
            conf = self._conf()
            if conf["attivo"] and conf["repo"] and "/" in conf["repo"]:
                try:
                    self.controlla(conf, applica=True)
                except Exception as e:  # noqa: BLE001 - un errore di rete non deve fermare il server
                    self.stato["errore"] = repr(e)
            attesa = max(5, self._conf()["intervallo_min"]) * 60
            for _ in range(attesa):
                if not self.attivo:
                    return
                time.sleep(1)

    def controlla(self, conf=None, applica=False):
        conf = conf or self._conf()
        self.stato["errore"] = None
        info = _get_json("%s/repos/%s/commits/%s" % (GITHUB_API, conf["repo"], conf["branch"]), conf["token"])
        sha = info.get("sha")
        self.stato["ultimo_controllo"] = time.time()
        self.stato["sha_remoto"] = sha
        self.stato["sha_installato"] = self._sha_installato()
        nuovo = bool(sha) and sha != self.stato["sha_installato"]
        self.stato["aggiornamento"] = nuovo
        if nuovo and applica:
            self.applica(conf, sha)
        return self.stato

    def applica(self, conf, sha):
        self.stato["in_corso"] = True
        try:
            tmp = os.path.join(DATI, "_aggiornamento")
            if os.path.exists(tmp):
                shutil.rmtree(tmp, ignore_errors=True)
            os.makedirs(tmp)
            tar = os.path.join(tmp, "repo.tar.gz")
            url = "%s/%s/tar.gz/%s" % (GITHUB_DL, conf["repo"], conf["branch"])
            req = urllib.request.Request(url, headers={"User-Agent": "mevo-regia"})
            if conf["token"]:
                req.add_header("Authorization", "Bearer " + conf["token"])
            with urllib.request.urlopen(req, timeout=60, context=_ctx()) as r, open(tar, "wb") as f:
                shutil.copyfileobj(r, f)
            with tarfile.open(tar) as t:
                membri = [m for m in t.getmembers() if not m.isdev()]
                t.extractall(tmp, members=_sicuri(membri, tmp))
            # Il tarball ha una cartella radice <repo>-<sha>/: trovala.
            voci = [d for d in os.listdir(tmp) if os.path.isdir(os.path.join(tmp, d)) and d != "__pycache__"]
            radice = os.path.join(tmp, voci[0]) if voci else tmp
            self._copia_codice(radice, BASE)
            with open(self._file_sha(), "w", encoding="utf-8") as f:
                f.write(sha)
            shutil.rmtree(tmp, ignore_errors=True)
            self.stato["sha_installato"] = sha
            self.stato["aggiornamento"] = False
        finally:
            self.stato["in_corso"] = False
        # Riavvio: il nuovo codice entra in vigore.
        threading.Timer(1.0, self.riavvia).start()

    def _copia_codice(self, sorgente, dest):
        for radice, cartelle, file in os.walk(sorgente):
            rel = os.path.relpath(radice, sorgente)
            parti = [] if rel == "." else rel.split(os.sep)
            if parti and parti[0] in PROTETTI:
                cartelle[:] = []
                continue
            cartelle[:] = [c for c in cartelle if c not in PROTETTI and c != "__pycache__"]
            for nome in file:
                if not nome.endswith(ESTENSIONI):
                    continue
                dst = os.path.join(dest, rel, nome) if rel != "." else os.path.join(dest, nome)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copy2(os.path.join(radice, nome), dst)


def _sicuri(membri, base):
    """Scarta i percorsi che uscirebbero dalla cartella (tar slip)."""
    reale = os.path.realpath(base)
    ok = []
    for m in membri:
        dest = os.path.realpath(os.path.join(base, m.name))
        if dest == reale or dest.startswith(reale + os.sep):
            ok.append(m)
    return ok


# Repo predefinito (impostato quando si pubblica su GitHub). Vuoto = nessun auto-aggiornamento.
REPO_PREDEFINITO = "Improntae/mevo-regia"
