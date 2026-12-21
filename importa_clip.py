#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Mevo Regia - Importa clip.

Strumento da eseguire su un PC "telecomando" (NON sul motore). Si inserisce una
scheda SD alla volta, si sceglie a quale camera appartiene, e lo strumento COPIA
i video sul PC rinominandoli con  camera + data  (es. Destra_2026-12-21_14-30-05.mp4).
Non cancella niente dalla SD. Interfaccia nel browser su http://localhost (dove il
browser ha i permessi sui file), stile regia. Solo libreria standard (Python 3.9+).

Avvio:  python3 importa_clip.py        (apre il browser da solo)
"""
import ctypes
import datetime
import json
import os
import shutil
import socket
import string
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORTA = 8099
CAMERE_DEFAULT = ["Destra", "Centro", "Sinistra"]
# estensioni video (e audio separata) da importare
ESTENSIONI = {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".ts", ".mts", ".m2ts",
              ".lrv", ".insv", ".wav", ".mxf", ".3gp", ".h264", ".hevc"}
SALTA_CARTELLE = {"System Volume Information", "$RECYCLE.BIN", ".Spotlight-V100",
                  ".Trashes", ".fseventsd", ".TemporaryItems", "FOUND.000"}

STATO = {
    "in_corso": False,
    "finito": False,
    "errore": "",
    "camera": "",
    "file_totali": 0,
    "file_fatti": 0,
    "byte_totali": 0,
    "byte_fatti": 0,
    "file_corrente": "",
    "destinazione": "",
    "copiati": [],  # {origine, destino, byte}
}
LOCK = threading.Lock()


# --------------------------------------------------------------- rilevamento SD

def _label_windows(root):
    try:
        buf = ctypes.create_unicode_buffer(261)
        fsbuf = ctypes.create_unicode_buffer(261)
        ctypes.windll.kernel32.GetVolumeInformationW(
            ctypes.c_wchar_p(root), buf, 260, None, None, None, fsbuf, 260)
        return buf.value or ""
    except Exception:
        return ""


def rileva_drive():
    """Elenca i supporti dove potrebbe esserci la SD. Mette per primi i rimovibili."""
    sistema = sys.platform
    out = []
    try:
        if sistema.startswith("win"):
            kernel32 = ctypes.windll.kernel32
            mask = kernel32.GetLogicalDrives()
            for i in range(26):
                if not (mask & (1 << i)):
                    continue
                root = "%s:\\" % string.ascii_uppercase[i]
                tipo = kernel32.GetDriveTypeW(ctypes.c_wchar_p(root))
                # 2=rimovibile, 3=fisso, 4=rete, 5=cd
                if tipo == 2:
                    etich = _label_windows(root)
                    out.append({"path": root, "nome": (etich + " " if etich else "") + "(%s)" % root.rstrip("\\"),
                                "rimovibile": True})
                elif tipo == 3 and string.ascii_uppercase[i] != "C":
                    etich = _label_windows(root)
                    out.append({"path": root, "nome": (etich + " " if etich else "") + "(%s)" % root.rstrip("\\"),
                                "rimovibile": False})
        elif sistema == "darwin":
            vol = "/Volumes"
            for nome in sorted(os.listdir(vol)):
                p = os.path.join(vol, nome)
                if os.path.isdir(p):
                    # il disco di avvio è di solito un link "Macintosh HD"; lo mettiamo per ultimo
                    avvio = os.path.realpath(p) == "/"
                    out.append({"path": p, "nome": nome, "rimovibile": not avvio})
        else:  # linux
            utente = os.environ.get("USER") or os.environ.get("LOGNAME") or ""
            for base in ("/media/" + utente, "/run/media/" + utente, "/media", "/mnt"):
                if os.path.isdir(base):
                    for nome in sorted(os.listdir(base)):
                        p = os.path.join(base, nome)
                        if os.path.isdir(p):
                            out.append({"path": p, "nome": nome, "rimovibile": True})
    except Exception as e:
        out.append({"path": "", "nome": "(errore elenco: %s)" % e, "rimovibile": False})
    # rimovibili per primi
    out.sort(key=lambda d: (not d["rimovibile"], d["nome"].lower()))
    return out


# --------------------------------------------------------------- scansione/copia

def trova_video(sorgente):
    files = []
    for radice, dirs, nomi in os.walk(sorgente):
        dirs[:] = [d for d in dirs if d not in SALTA_CARTELLE and not d.startswith(".")]
        for n in nomi:
            if os.path.splitext(n)[1].lower() in ESTENSIONI:
                p = os.path.join(radice, n)
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                files.append((p, st.st_size, st.st_mtime))
    files.sort(key=lambda t: t[2])  # per data
    return files


def _nome_pulito(testo):
    ok = "-_. "
    s = "".join(c if (c.isalnum() or c in ok) else "_" for c in testo).strip()
    return s or "Camera"


def esegui_import(sorgente, camera, destinazione):
    camera = _nome_pulito(camera)
    try:
        video = trova_video(sorgente)
        os.makedirs(destinazione, exist_ok=True)
        with LOCK:
            STATO["file_totali"] = len(video)
            STATO["byte_totali"] = sum(v[1] for v in video)
            STATO["byte_fatti"] = 0
            STATO["file_fatti"] = 0
            STATO["copiati"] = []
            STATO["destinazione"] = destinazione
        usati = set()
        for origine, dim, mtime in video:
            dt = datetime.datetime.fromtimestamp(mtime)
            ext = os.path.splitext(origine)[1].lower()
            base = "%s_%s_%s" % (camera, dt.strftime("%Y-%m-%d"), dt.strftime("%H-%M-%S"))
            nome = base + ext
            n = 2
            while nome.lower() in usati or os.path.exists(os.path.join(destinazione, nome)):
                nome = "%s-%d%s" % (base, n, ext)
                n += 1
            usati.add(nome.lower())
            destino = os.path.join(destinazione, nome)
            with LOCK:
                STATO["file_corrente"] = os.path.basename(origine) + "  →  " + nome
            try:
                shutil.copy2(origine, destino)
            except Exception as e:
                with LOCK:
                    STATO["copiati"].append({"origine": origine, "destino": "ERRORE: %s" % e, "byte": 0})
                continue
            with LOCK:
                STATO["file_fatti"] += 1
                STATO["byte_fatti"] += dim
                STATO["copiati"].append({"origine": os.path.basename(origine), "destino": nome, "byte": dim})
        with LOCK:
            STATO["file_corrente"] = ""
            STATO["finito"] = True
            STATO["in_corso"] = False
    except Exception as e:
        with LOCK:
            STATO["errore"] = str(e)
            STATO["finito"] = True
            STATO["in_corso"] = False


# --------------------------------------------------------------- server web

class Handler(BaseHTTPRequestHandler):
    def _invia(self, codice, corpo, ctype="application/json; charset=utf-8"):
        if isinstance(corpo, (dict, list)):
            corpo = json.dumps(corpo, ensure_ascii=False).encode("utf-8")
        elif isinstance(corpo, str):
            corpo = corpo.encode("utf-8")
        self.send_response(codice)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(corpo)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(corpo)

    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path == "/" or self.path.startswith("/?"):
            return self._invia(200, PAGINA, "text/html; charset=utf-8")
        if self.path == "/api/init":
            return self._invia(200, {
                "camere": CAMERE_DEFAULT,
                "drive": rileva_drive(),
                "dest_default": os.path.join(os.path.expanduser("~"), "Clip Mevo"),
            })
        if self.path == "/api/drive":
            return self._invia(200, {"drive": rileva_drive()})
        if self.path == "/api/avanzamento":
            with LOCK:
                return self._invia(200, dict(STATO))
        return self._invia(404, {"errore": "non trovato"})

    def do_POST(self):
        if self.path != "/api/importa":
            return self._invia(404, {"errore": "non trovato"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            dati = json.loads(self.rfile.read(n) or b"{}")
        except Exception as e:
            return self._invia(400, {"errore": "richiesta non valida: %s" % e})
        sorgente = (dati.get("sorgente") or "").strip()
        camera = (dati.get("camera") or "").strip()
        dest = (dati.get("destinazione") or "").strip()
        if not sorgente or not os.path.isdir(sorgente):
            return self._invia(400, {"errore": "Sorgente non valida (la SD è inserita?)"})
        if not camera:
            return self._invia(400, {"errore": "Scegli la camera"})
        if not dest:
            return self._invia(400, {"errore": "Scegli la cartella di destinazione"})
        with LOCK:
            if STATO["in_corso"]:
                return self._invia(409, {"errore": "Import già in corso"})
            STATO.update({"in_corso": True, "finito": False, "errore": "", "camera": camera,
                          "file_totali": 0, "file_fatti": 0, "byte_totali": 0, "byte_fatti": 0,
                          "file_corrente": "", "destinazione": dest, "copiati": []})
        threading.Thread(target=esegui_import, args=(sorgente, camera, dest), daemon=True).start()
        return self._invia(200, {"ok": True})


PAGINA = """<!DOCTYPE html>
<html lang="it"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Mevo Regia — Importa clip</title>
<style>
 :root{--bg:#0d0f12;--card:#161a1f;--bordo:#2a2f36;--txt:#e9edf1;--sub:#9aa4af;--acc:#2f7fff;--ok:#2ecc71;--err:#ff5a5a}
 *{box-sizing:border-box} body{margin:0;background:var(--bg);color:var(--txt);font:15px/1.5 system-ui,Segoe UI,Roboto,sans-serif}
 header{padding:18px 22px;border-bottom:1px solid var(--bordo);display:flex;align-items:center;gap:10px}
 header b{color:var(--acc)} .wrap{max-width:720px;margin:0 auto;padding:22px}
 .card{background:var(--card);border:1px solid var(--bordo);border-radius:14px;padding:18px;margin-bottom:16px}
 h2{font-size:15px;margin:0 0 12px;color:var(--sub);text-transform:uppercase;letter-spacing:.04em}
 label{display:block;margin:10px 0 6px;color:var(--sub);font-size:13px}
 input[type=text],select{width:100%;padding:11px 12px;background:#0f1216;border:1px solid var(--bordo);border-radius:10px;color:var(--txt);font-size:15px}
 .drive{display:flex;align-items:center;gap:10px;padding:11px 12px;border:1px solid var(--bordo);border-radius:10px;margin-bottom:8px;cursor:pointer}
 .drive:hover{border-color:var(--acc)} .drive.sel{border-color:var(--acc);background:#15233f}
 .drive .pallino{width:14px;height:14px;border-radius:50%;border:2px solid var(--sub);flex:0 0 auto}
 .drive.sel .pallino{border-color:var(--acc);background:var(--acc)}
 .drive .rim{margin-left:auto;font-size:12px;color:var(--ok)} .drive .fis{margin-left:auto;font-size:12px;color:var(--sub)}
 .camere{display:flex;flex-wrap:wrap;gap:8px} .camera{padding:9px 16px;border:1px solid var(--bordo);border-radius:999px;cursor:pointer}
 .camera.sel{background:var(--acc);border-color:var(--acc);color:#fff}
 .riga{display:flex;gap:10px;align-items:center} .riga>button{white-space:nowrap}
 button{background:var(--acc);color:#fff;border:0;border-radius:10px;padding:12px 20px;font-size:15px;font-weight:600;cursor:pointer}
 button.ghost{background:transparent;border:1px solid var(--bordo);color:var(--txt);font-weight:500;padding:9px 14px}
 button:disabled{opacity:.5;cursor:default}
 .avvia{width:100%;padding:15px;font-size:16px;margin-top:4px}
 .barra{height:12px;background:#0f1216;border-radius:8px;overflow:hidden;border:1px solid var(--bordo)}
 .barra>i{display:block;height:100%;background:var(--acc);width:0;transition:width .3s}
 .muted{color:var(--sub);font-size:13px} .ok{color:var(--ok)} .err{color:var(--err)}
 .lista{max-height:220px;overflow:auto;margin-top:10px;font-size:13px}
 .lista div{padding:4px 0;border-bottom:1px solid #20262d;display:flex;justify-content:space-between;gap:10px}
 .hint{font-size:12px;color:var(--sub);margin-top:6px}
 .nascondi{display:none}
</style></head>
<body>
<header><b>Mevo Regia</b> · Importa clip <span class="muted" style="margin-left:auto">gira su questo PC — non tocca il motore</span></header>
<div class="wrap">

 <div class="card" id="card-config">
  <h2>1 · Scheda SD</h2>
  <div class="riga"><div style="flex:1" id="lista-drive" class="muted">cerco i supporti…</div><button class="ghost" onclick="caricaDrive()">Aggiorna</button></div>
  <label>oppure percorso manuale della SD</label>
  <input type="text" id="sorgente-manuale" placeholder="es. E:\\  oppure  /Volumes/MEVO">

  <h2 style="margin-top:20px">2 · Camera di questa SD</h2>
  <div class="camere" id="camere"></div>
  <input type="text" id="camera-altra" placeholder="…oppure scrivi un altro nome" style="margin-top:8px">

  <h2 style="margin-top:20px">3 · Dove salvare (su questo PC)</h2>
  <input type="text" id="dest" placeholder="cartella di destinazione">
  <div class="hint">I file verranno copiati qui, rinominati <b>Camera_data_ora</b>. La SD non viene toccata.</div>

  <button class="avvia" id="btn-importa" onclick="importa()">Importa le clip</button>
  <div id="msg" class="hint"></div>
 </div>

 <div class="card nascondi" id="card-avanz">
  <h2>Import in corso</h2>
  <div class="barra"><i id="barra"></i></div>
  <div class="muted" id="avanz-testo" style="margin-top:8px"></div>
  <div class="muted" id="file-corr" style="margin-top:4px"></div>
  <div class="lista" id="lista-copiati"></div>
  <button class="ghost nascondi" id="btn-altra" style="margin-top:12px" onclick="ripristina()">Importa un'altra SD</button>
 </div>

</div>
<script>
let drive=[], sorgenteSel="", cameraSel="";
const $=s=>document.querySelector(s);
async function init(){
  const r=await (await fetch('/api/init')).json();
  $('#dest').value=r.dest_default;
  const cont=$('#camere'); cont.innerHTML='';
  r.camere.forEach(c=>{const d=document.createElement('div');d.className='camera';d.textContent=c;
    d.onclick=()=>{document.querySelectorAll('.camera').forEach(x=>x.classList.remove('sel'));d.classList.add('sel');cameraSel=c;$('#camera-altra').value='';};
    cont.appendChild(d);});
  drive=r.drive; mostraDrive();
}
function mostraDrive(){
  const box=$('#lista-drive');
  if(!drive.length){box.innerHTML='<span class="muted">Nessun supporto rimovibile trovato. Usa il percorso manuale sotto.</span>';return;}
  box.className=''; box.innerHTML='';
  drive.forEach(d=>{const el=document.createElement('div');el.className='drive';
    el.innerHTML='<span class="pallino"></span><span>'+d.nome+'</span>'+(d.rimovibile?'<span class="rim">rimovibile</span>':'<span class="fis">fisso</span>');
    el.onclick=()=>{document.querySelectorAll('.drive').forEach(x=>x.classList.remove('sel'));el.classList.add('sel');sorgenteSel=d.path;$('#sorgente-manuale').value='';};
    box.appendChild(el);});
}
async function caricaDrive(){const r=await(await fetch('/api/drive')).json();drive=r.drive;sorgenteSel="";mostraDrive();}
function sorgente(){const m=$('#sorgente-manuale').value.trim();return m||sorgenteSel;}
function camera(){const a=$('#camera-altra').value.trim();return a||cameraSel;}
async function importa(){
  const msg=$('#msg'); msg.textContent='';
  if(!sorgente()){msg.innerHTML='<span class="err">Scegli la SD (o scrivi il percorso).</span>';return;}
  if(!camera()){msg.innerHTML='<span class="err">Scegli la camera.</span>';return;}
  if(!$('#dest').value.trim()){msg.innerHTML='<span class="err">Scegli la cartella di destinazione.</span>';return;}
  $('#btn-importa').disabled=true;
  const r=await fetch('/api/importa',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({sorgente:sorgente(),camera:camera(),destinazione:$('#dest').value.trim()})});
  const j=await r.json();
  if(!r.ok){msg.innerHTML='<span class="err">'+(j.errore||'errore')+'</span>';$('#btn-importa').disabled=false;return;}
  $('#card-config').classList.add('nascondi'); $('#card-avanz').classList.remove('nascondi');
  segui();
}
function fmtByte(b){if(b>1e9)return (b/1e9).toFixed(2)+' GB';if(b>1e6)return (b/1e6).toFixed(1)+' MB';return (b/1e3|0)+' KB';}
async function segui(){
  const s=await(await fetch('/api/avanzamento')).json();
  const perc=s.byte_totali?Math.round(s.byte_fatti*100/s.byte_totali):(s.finito?100:0);
  $('#barra').style.width=perc+'%';
  $('#avanz-testo').textContent='Camera '+s.camera+' — '+s.file_fatti+' / '+s.file_totali+' file  ('+fmtByte(s.byte_fatti)+' / '+fmtByte(s.byte_totali)+')';
  $('#file-corr').textContent=s.file_corrente||'';
  const l=$('#lista-copiati'); l.innerHTML='';
  s.copiati.slice().reverse().slice(0,40).forEach(c=>{const d=document.createElement('div');
    d.innerHTML='<span>'+c.origine+'</span><span class="'+(c.destino.indexOf('ERRORE')===0?'err':'ok')+'">'+c.destino+'</span>';l.appendChild(d);});
  if(s.finito){
    if(s.errore){$('#file-corr').innerHTML='<span class="err">Errore: '+s.errore+'</span>';}
    else{$('#file-corr').innerHTML='<span class="ok">Fatto · '+s.file_fatti+' file in '+s.destinazione+'</span>';}
    $('#btn-altra').classList.remove('nascondi'); return;
  }
  setTimeout(segui,600);
}
function ripristina(){$('#card-avanz').classList.add('nascondi');$('#card-config').classList.remove('nascondi');
  $('#btn-importa').disabled=false;$('#msg').textContent='';caricaDrive();}
init();
</script>
</body></html>"""


def _apri_browser(url):
    try:
        webbrowser.open(url)
    except Exception:
        pass


def main():
    porta = PORTA
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", porta), Handler)
    except OSError:
        porta = 0
        srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        porta = srv.server_address[1]
    url = "http://localhost:%d/" % porta
    print("Mevo Regia — Importa clip")
    print("Apri nel browser:  %s" % url)
    print("(chiudi questa finestra per uscire)")
    threading.Timer(0.8, _apri_browser, args=(url,)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
