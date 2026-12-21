"""Crea i pacchetti distribuibili di Mevo Regia in dist/:
  - MevoRegia-windows.zip : autonomo (Python e ffmpeg inclusi, niente da installare)
  - MevoRegia-mac.zip      : MediaMTX incluso; Python di sistema, ffmpeg via Homebrew
  - MevoRegia-linux.zip    : MediaMTX incluso (amd64 + arm64/Raspberry); Python e ffmpeg di sistema

Uso: python prove/crea-pacchetti.py [windows|mac|linux ...]   (senza argomenti: tutti)
"""
import os
import stat
import subprocess
import sys
import zipfile

QUI = os.path.dirname(os.path.abspath(__file__))
WEBAPP = os.path.dirname(QUI)
PROGETTO = os.path.dirname(WEBAPP)
DIST = os.path.join(PROGETTO, "dist")
TOOLS = os.path.join(PROGETTO, "tools")
RADICE = "MevoRegia"

COMUNI = ["server.py", "scanner.py", "aggiornatore.py", "mevo_camera.py", "importa_clip.py", "LEGGIMI.md",
          "prove/sonda-protocollo.py",
          "static/index.html", "static/app.js", "static/style.css"]
TESTO = (".command", ".sh", ".py", ".md", ".html", ".js", ".css", ".bat")


def _info(nome_arc, modo, data=b""):
    info = zipfile.ZipInfo(nome_arc, date_time=(2026, 12, 18, 12, 0, 0))
    info.create_system = 3  # Unix: conserva i permessi
    info.compress_type = zipfile.ZIP_DEFLATED
    if nome_arc.endswith("/"):
        info.external_attr = (stat.S_IFDIR | modo) << 16 | 0x10
    else:
        info.external_attr = (stat.S_IFREG | modo) << 16
    return info


def _aggiungi(z, nome_arc, sorgente, eseguibile=False):
    with open(sorgente, "rb") as f:
        dati = f.read()
    if nome_arc.endswith(TESTO):
        dati = dati.replace(b"\r\n", b"\n")
        if nome_arc.endswith(".bat"):
            dati = dati.replace(b"\n", b"\r\n")  # i .bat vogliono CRLF
    z.writestr(_info(nome_arc, 0o755 if eseguibile else 0o644), dati)


def _aggiungi_cartella(z, prefisso_arc, cartella, eseguibili=()):
    for radice, _, file in os.walk(cartella):
        for nome in file:
            pieno = os.path.join(radice, nome)
            rel = os.path.relpath(pieno, cartella).replace("\\", "/")
            arc = prefisso_arc + "/" + rel
            _aggiungi(z, arc, pieno, eseguibile=rel in eseguibili or nome == "mediamtx")


def _dir_vuote(z, nomi):
    for n in nomi:
        z.writestr(_info(RADICE + "/" + n + "/", 0o755), b"")


def _sha_head():
    try:
        return subprocess.run(["git", "-C", WEBAPP, "rev-parse", "HEAD"],
                              capture_output=True, text=True).stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def costruisci(target):
    sha = _sha_head()
    os.makedirs(DIST, exist_ok=True)
    out = os.path.join(DIST, "MevoRegia-%s.zip" % target)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for rel in COMUNI:
            _aggiungi(z, RADICE + "/" + rel, os.path.join(WEBAPP, rel))

        if target == "windows":
            _aggiungi(z, RADICE + "/Avvia Mevo Regia.bat", os.path.join(QUI, "avvia-windows-pacchetto.bat"))
            _aggiungi(z, RADICE + "/Importa clip.bat", os.path.join(QUI, "importa-windows-pacchetto.bat"))
            _aggiungi(z, RADICE + "/bin/ffmpeg.exe", os.path.join(TOOLS, "ffmpeg", "bin", "ffmpeg.exe"))
            _aggiungi_cartella(z, RADICE + "/bin/mediamtx-windows-amd64", os.path.join(WEBAPP, "bin", "mediamtx-windows-amd64"))
            _aggiungi_cartella(z, RADICE + "/python", os.path.join(TOOLS, "python-embed-win"))

        elif target == "mac":
            for f in ("avvia-mac.command", "avvia-motore-mac.sh", "installa-mac.command", "disinstalla-mac.command",
                      "importa-clip-mac.command"):
                _aggiungi(z, RADICE + "/" + f, os.path.join(WEBAPP, f), eseguibile=True)
            for arch in ("darwin-arm64", "darwin-amd64"):
                _aggiungi_cartella(z, RADICE + "/bin/mediamtx-" + arch, os.path.join(WEBAPP, "bin", "mediamtx-" + arch))

        elif target == "linux":
            _aggiungi(z, RADICE + "/avvia-linux.sh", os.path.join(WEBAPP, "avvia-linux.sh"), eseguibile=True)
            _aggiungi(z, RADICE + "/importa-clip-linux.sh", os.path.join(WEBAPP, "importa-clip-linux.sh"), eseguibile=True)
            for arch in ("linux-amd64", "linux-arm64"):
                _aggiungi_cartella(z, RADICE + "/bin/mediamtx-" + arch, os.path.join(WEBAPP, "bin", "mediamtx-" + arch))

        _dir_vuote(z, ("dati", "registrazioni"))
        # Segna la versione gia' installata (l'HEAD pubblicato), cosi' il primo avvio
        # non scarica subito un aggiornamento identico.
        if sha:
            z.writestr(_info(RADICE + "/dati/versione-installata.txt", 0o644), sha.encode())
    print("%-28s %6.1f MB" % (out, os.path.getsize(out) / 1e6))


def main(argv):
    target = argv or ["windows", "mac", "linux"]
    for t in target:
        costruisci(t)


if __name__ == "__main__":
    main(sys.argv[1:])
