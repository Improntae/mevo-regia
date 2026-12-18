"""Crea dist/MevoRegia-mac.zip con i permessi di esecuzione corretti per macOS."""
import os
import stat
import sys
import zipfile

QUI = os.path.dirname(os.path.abspath(__file__))
WEBAPP = os.path.dirname(QUI)
DIST = os.path.join(os.path.dirname(WEBAPP), "dist")
RADICE = "MevoRegia"

INCLUDI = [
    "server.py", "scanner.py", "avvia-mac.command", "LEGGIMI.md",
    "static/index.html", "static/app.js", "static/style.css",
    "bin/mediamtx-darwin-arm64/mediamtx", "bin/mediamtx-darwin-arm64/LICENSE",
    "bin/mediamtx-darwin-amd64/mediamtx", "bin/mediamtx-darwin-amd64/LICENSE",
]
ESEGUIBILI = {"avvia-mac.command", "server.py", "bin/mediamtx-darwin-arm64/mediamtx", "bin/mediamtx-darwin-amd64/mediamtx"}


def main():
    os.makedirs(DIST, exist_ok=True)
    destinazione = os.path.join(DIST, "MevoRegia-mac.zip")
    with zipfile.ZipFile(destinazione, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for rel in INCLUDI:
            sorgente = os.path.join(WEBAPP, rel)
            with open(sorgente, "rb") as f:
                dati = f.read()
            if rel.endswith((".command", ".py", ".md", ".html", ".js", ".css")):
                dati = dati.replace(b"\r\n", b"\n")
            info = zipfile.ZipInfo(RADICE + "/" + rel, date_time=(2026, 12, 18, 12, 0, 0))
            info.create_system = 3  # Unix: cosi' macOS legge i permessi
            modo = 0o755 if rel in ESEGUIBILI else 0o644
            info.external_attr = (stat.S_IFREG | modo) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, dati)
        for cartella in ("dati/", "registrazioni/"):
            info = zipfile.ZipInfo(RADICE + "/" + cartella, date_time=(2026, 12, 18, 12, 0, 0))
            info.create_system = 3
            info.external_attr = (stat.S_IFDIR | 0o755) << 16 | 0x10
            z.writestr(info, b"")
    print(destinazione, round(os.path.getsize(destinazione) / 1e6, 1), "MB")


if __name__ == "__main__":
    sys.exit(main())
