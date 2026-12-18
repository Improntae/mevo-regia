"""Scansione della rete locale per trovare le camere Mevo e capire che servizi espongono.

Solo libreria standard di Python (3.9+), funziona su macOS, Windows e Linux.
Fasi: interfacce locali, mDNS/Bonjour, SSDP/UPnP, ricerca host sulla /24,
tabella ARP, scansione approfondita delle porte delle camere, sonde sulle porte aperte.
Il risultato e' un report JSON da riportare sul PC di analisi.
"""
import concurrent.futures
import ipaddress
import json
import os
import platform
import random
import re
import socket
import ssl
import struct
import subprocess
import threading
import time
import urllib.request

SISTEMA = platform.system()

# Porte provate su ogni host della rete per trovarlo e capire cos'e'.
PORTE_RAPIDE = [
    21, 22, 23, 53, 80, 81, 443, 554, 1935, 3000, 4000, 5000, 5001, 5555,
    5960, 5961, 5962, 6000, 7000, 7070, 8000, 8008, 8080, 8081, 8088, 8443,
    8554, 8888, 8890, 9000, 9090, 9100, 9443, 10000,
    # Porte di controllo Mevo (TCP). La 4201 (uscita SRT) e' UDP, quindi non si sonda qui.
    38000, 38001, 49152,
]

# Tipi di servizio Bonjour chiesti sempre, oltre a quelli che la rete annuncia.
# "_ls-cameraman._tcp" e' il servizio di controllo delle Mevo (da Mevo Studio 4.3.2,
# JmDnsBrowser.MEVO_SERVICE_TYPE); vedi docs/protocollo.md.
TIPI_MDNS_NOTI = [
    "_ls-cameraman._tcp", "_mevo-studio._tcp", "_mevo._tcp", "_mevo._udp", "_livestream._tcp",
    "_logitech._tcp", "_ndi._tcp", "_rtsp._tcp", "_rtmp._tcp", "_srt._udp",
    "_http._tcp", "_https._tcp", "_ssh._tcp", "_device-info._tcp", "_hap._tcp",
    "_airplay._tcp", "_raop._tcp", "_googlecast._tcp", "_workstation._tcp",
]

PAROLE_MEVO = ("mevo", "logitech", "livestream", "cameraman")
# Prefissi MAC (OUI) delle Mevo: utili per riconoscerle anche quando Bonjour non risponde.
# 38:f0:c8 = Livestream (Mevo Start), ricavato dai MAC delle camere.
OUI_MEVO = ("38:f0:c8",)

QTYPE = {"A": 1, "PTR": 12, "TXT": 16, "AAAA": 28, "SRV": 33, "ANY": 255}
QTYPE_NOME = {v: k for k, v in QTYPE.items()}


# ---------------------------------------------------------------- interfacce

def ip_locali():
    """IPv4 privati di questa macchina (esclude loopback e link-local)."""
    trovati = []

    def aggiungi(ip):
        try:
            ind = ipaddress.ip_address(ip)
        except ValueError:
            return
        if ind.version == 4 and ind.is_private and not ind.is_loopback and not ind.is_link_local:
            if ip not in trovati:
                trovati.append(ip)

    # Interfaccia della rotta di default (non invia pacchetti).
    for destinazione in ("192.0.2.1", "10.255.255.254"):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect((destinazione, 9))
            aggiungi(s.getsockname()[0])
            s.close()
        except OSError:
            pass

    comandi = []
    if SISTEMA == "Windows":
        comandi.append(["ipconfig"])
    elif SISTEMA == "Darwin":
        comandi.append(["ifconfig"])
    else:
        comandi.extend([["ip", "-4", "addr"], ["ifconfig"]])
    for cmd in comandi:
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=5, errors="replace").stdout
        except (OSError, subprocess.SubprocessError):
            continue
        for ip in re.findall(r"(?:inet |IPv4[^:]*:\s*)(\d+\.\d+\.\d+\.\d+)", out):
            aggiungi(ip)

    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            aggiungi(info[4][0])
    except OSError:
        pass
    return trovati


# ---------------------------------------------------------------- DNS / mDNS

def _codifica_nome(nome):
    out = b""
    for parte in nome.rstrip(".").split("."):
        b = parte.encode("utf-8")
        out += bytes([len(b)]) + b
    return out + b"\x00"


def _leggi_nome(dati, pos, profondita=0):
    etichette = []
    salto_fatto = False
    pos_ritorno = pos
    while True:
        if pos >= len(dati) or profondita > 20:
            raise ValueError("nome DNS non valido")
        lung = dati[pos]
        if lung == 0:
            pos += 1
            break
        if lung & 0xC0 == 0xC0:
            puntatore = ((lung & 0x3F) << 8) | dati[pos + 1]
            if not salto_fatto:
                pos_ritorno = pos + 2
            salto_fatto = True
            pos = puntatore
            profondita += 1
            continue
        pos += 1
        etichette.append(dati[pos:pos + lung].decode("utf-8", "replace"))
        pos += lung
    return ".".join(etichette), (pos_ritorno if salto_fatto else pos)


def costruisci_query(domande, qid=0):
    """domande: lista di (nome, tipo)."""
    msg = struct.pack(">HHHHHH", qid, 0, len(domande), 0, 0, 0)
    for nome, tipo in domande:
        msg += _codifica_nome(nome) + struct.pack(">HH", QTYPE[tipo], 1)
    return msg


def analizza_risposta(dati):
    """Restituisce la lista dei record (risposte + autorita' + aggiuntivi)."""
    if len(dati) < 12:
        return []
    _, flag, qd, an, ns, ar = struct.unpack(">HHHHHH", dati[:12])
    pos = 12
    for _ in range(qd):
        _, pos = _leggi_nome(dati, pos)
        pos += 4
    record = []
    for _ in range(an + ns + ar):
        nome, pos = _leggi_nome(dati, pos)
        tipo, classe, ttl, lung = struct.unpack(">HHIH", dati[pos:pos + 10])
        pos += 10
        rd = dati[pos:pos + lung]
        inizio_rd = pos
        pos += lung
        r = {"nome": nome, "tipo": QTYPE_NOME.get(tipo, str(tipo)), "ttl": ttl}
        try:
            if tipo == 1 and lung == 4:
                r["valore"] = socket.inet_ntoa(rd)
            elif tipo == 28 and lung == 16:
                r["valore"] = socket.inet_ntop(socket.AF_INET6, rd)
            elif tipo == 12:
                r["valore"], _ = _leggi_nome(dati, inizio_rd)
            elif tipo == 33:
                prio, peso, porta = struct.unpack(">HHH", rd[:6])
                destinazione, _ = _leggi_nome(dati, inizio_rd + 6)
                r["valore"] = {"priorita": prio, "peso": peso, "porta": porta, "host": destinazione}
            elif tipo == 16:
                voci, i = [], 0
                while i < len(rd):
                    l = rd[i]
                    voci.append(rd[i + 1:i + 1 + l].decode("utf-8", "replace"))
                    i += 1 + l
                r["valore"] = voci
            else:
                r["valore"] = rd.hex()
        except (ValueError, struct.error, OSError):
            r["valore"] = rd.hex()
        record.append(r)
    return record


def _socket_mdns(ip_locali_):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("", 0))
    s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
    s.settimeout(0.3)
    return s


def _invia_mdns(s, ip_locali_, domande):
    msg = costruisci_query(domande)
    destinazioni = ip_locali_ or [None]
    for ip in destinazioni:
        try:
            if ip:
                s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(ip))
            s.sendto(msg, ("224.0.0.251", 5353))
        except OSError:
            pass


def _ricevi(s, durata, raccolta, mittenti):
    fine = time.time() + durata
    while time.time() < fine:
        try:
            dati, mitt = s.recvfrom(9000)
        except socket.timeout:
            continue
        except OSError:
            break
        try:
            rec = analizza_risposta(dati)
        except (ValueError, struct.error, IndexError):
            continue
        for r in rec:
            r["da"] = mitt[0]
            chiave = json.dumps([r["nome"], r["tipo"], r["valore"]], sort_keys=True)
            if chiave not in raccolta:
                raccolta[chiave] = r
        mittenti.add(mitt[0])


def scopri_mdns(ip_locali_, log=lambda m: None):
    """Interroga Bonjour/mDNS. Le risposte arrivano in unicast (query 'legacy' da porta effimera)."""
    s = _socket_mdns(ip_locali_)
    raccolta, mittenti = {}, set()
    try:
        domande = [("_services._dns-sd._udp.local", "PTR")] + [(t + ".local", "PTR") for t in TIPI_MDNS_NOTI]
        for blocco in range(0, len(domande), 8):
            _invia_mdns(s, ip_locali_, domande[blocco:blocco + 8])
        _ricevi(s, 2.5, raccolta, mittenti)

        tipi = {r["valore"] for r in raccolta.values() if r["tipo"] == "PTR" and r["nome"].startswith("_services._dns-sd")}
        nuovi = [(t, "PTR") for t in tipi if t.split(".local")[0] not in TIPI_MDNS_NOTI]
        if nuovi:
            log("mDNS: %d tipi di servizio annunciati" % len(tipi))
            for blocco in range(0, len(nuovi), 8):
                _invia_mdns(s, ip_locali_, nuovi[blocco:blocco + 8])
            _ricevi(s, 2.0, raccolta, mittenti)

        istanze = {r["valore"] for r in raccolta.values()
                   if r["tipo"] == "PTR" and not r["nome"].startswith("_services._dns-sd")}
        con_srv = {r["nome"] for r in raccolta.values() if r["tipo"] == "SRV"}
        mancanti = [i for i in istanze if i not in con_srv]
        if mancanti:
            dom = []
            for i in mancanti:
                dom += [(i, "SRV"), (i, "TXT")]
            for blocco in range(0, len(dom), 8):
                _invia_mdns(s, ip_locali_, dom[blocco:blocco + 8])
            _ricevi(s, 1.5, raccolta, mittenti)

        host_senza_ip = set()
        a_noti = {r["nome"] for r in raccolta.values() if r["tipo"] == "A"}
        for r in raccolta.values():
            if r["tipo"] == "SRV" and r["valore"]["host"] not in a_noti:
                host_senza_ip.add(r["valore"]["host"])
        if host_senza_ip:
            _invia_mdns(s, ip_locali_, [(h, "A") for h in host_senza_ip])
            _ricevi(s, 1.0, raccolta, mittenti)
    finally:
        s.close()

    record = list(raccolta.values())
    a = {}
    for r in record:
        if r["tipo"] == "A":
            a.setdefault(r["nome"], set()).add(r["valore"])
    srv = {r["nome"]: r["valore"] for r in record if r["tipo"] == "SRV"}
    txt = {r["nome"]: r["valore"] for r in record if r["tipo"] == "TXT"}
    servizi = []
    for r in record:
        if r["tipo"] != "PTR" or r["nome"].startswith("_services._dns-sd"):
            continue
        istanza = r["valore"]
        info = srv.get(istanza, {})
        host = info.get("host", "")
        ips = sorted(a.get(host, set())) or [r["da"]]
        servizi.append({
            "tipo": r["nome"],
            "istanza": istanza,
            "host": host,
            "porta": info.get("porta"),
            "ip": ips,
            "txt": txt.get(istanza, []),
        })
    return {"servizi": servizi, "record": record, "risponditori": sorted(mittenti)}


# ---------------------------------------------------------------- SSDP / UPnP

def scopri_ssdp(ip_locali_, durata=3.0):
    msg = ("M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: \"ssdp:discover\"\r\n"
           "MX: 2\r\nST: ssdp:all\r\n\r\n").encode()
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    s.bind(("", 0))
    s.settimeout(0.3)
    s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
    for ip in ip_locali_ or [None]:
        try:
            if ip:
                s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(ip))
            s.sendto(msg, ("239.255.255.250", 1900))
        except OSError:
            pass
    risposte = {}
    fine = time.time() + durata
    while time.time() < fine:
        try:
            dati, mitt = s.recvfrom(4096)
        except socket.timeout:
            continue
        except OSError:
            break
        intestazioni = {}
        for riga in dati.decode("utf-8", "replace").split("\r\n")[1:]:
            if ":" in riga:
                k, v = riga.split(":", 1)
                intestazioni[k.strip().lower()] = v.strip()
        chiave = (mitt[0], intestazioni.get("usn", ""))
        risposte[chiave] = {"ip": mitt[0], "intestazioni": intestazioni}
    s.close()

    descrizioni = {}
    for r in risposte.values():
        loc = r["intestazioni"].get("location", "")
        if not loc or loc in descrizioni:
            continue
        try:
            with urllib.request.urlopen(loc, timeout=2) as resp:
                xml = resp.read(16384).decode("utf-8", "replace")
            campi = {}
            for tag in ("friendlyName", "manufacturer", "modelName", "modelNumber", "modelDescription", "serialNumber", "UDN"):
                m = re.search(r"<%s>(.*?)</%s>" % (tag, tag), xml, re.S)
                if m:
                    campi[tag] = m.group(1).strip()
            descrizioni[loc] = campi
        except Exception as e:  # noqa: BLE001 - qualsiasi errore di rete va solo annotato
            descrizioni[loc] = {"errore": str(e)}
    return {"risposte": list(risposte.values()), "descrizioni": descrizioni}


# ---------------------------------------------------------------- TCP

def prova_porta(ip, porta, timeout=0.35):
    """'aperta', 'chiusa' (host vivo, porta rifiutata) o None (nessuna risposta)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        codice = s.connect_ex((ip, porta))
    except OSError:
        return None
    finally:
        s.close()
    if codice == 0:
        return "aperta"
    if codice in (61, 111, 10061):  # ECONNREFUSED su macOS, Linux, Windows
        return "chiusa"
    return None


def sonda_porta(ip, porta):
    """Legge un eventuale banner e prova HTTP (e HTTPS) per capire che servizio c'e'."""
    risultato = {"porta": porta}
    try:
        with socket.create_connection((ip, porta), timeout=2) as s:
            s.settimeout(1.5)
            try:
                banner = s.recv(512)
            except socket.timeout:
                banner = b""
            if banner:
                risultato["banner_hex"] = banner.hex()
                risultato["banner_testo"] = banner.decode("latin-1")
    except OSError as e:
        risultato["errore"] = str(e)
        return risultato

    for schema in ("http", "https"):
        try:
            s = socket.create_connection((ip, porta), timeout=2)
            if schema == "https":
                ctx = ssl.create_default_context()
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
                s = ctx.wrap_socket(s, server_hostname=ip)
                cert = s.getpeercert(binary_form=True)
                if cert:
                    risultato["tls_cert_sha256"] = __import__("hashlib").sha256(cert).hexdigest()
            s.settimeout(2)
            s.sendall(("GET / HTTP/1.0\r\nHost: %s\r\nUser-Agent: mevo-regia-scan\r\n\r\n" % ip).encode())
            dati = b""
            while len(dati) < 4096:
                pezzo = s.recv(4096)
                if not pezzo:
                    break
                dati += pezzo
            s.close()
            if dati.startswith(b"HTTP/"):
                testo = dati.decode("latin-1")
                testa, _, corpo = testo.partition("\r\n\r\n")
                risultato[schema] = {"risposta": testa.split("\r\n"), "corpo": corpo[:1500]}
                break
            if dati and "risposta_grezza_hex" not in risultato:
                risultato["risposta_grezza_hex"] = dati[:256].hex()
        except (OSError, ssl.SSLError, ValueError):
            continue
    return risultato


def tabella_arp():
    cmd = ["arp", "-a"] if SISTEMA == "Windows" else ["arp", "-an"]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=5, errors="replace").stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    voci = {}
    for riga in out.splitlines():
        ip = re.search(r"(\d+\.\d+\.\d+\.\d+)", riga)
        mac = re.search(r"([0-9a-fA-F]{1,2}[:-]){5}[0-9a-fA-F]{1,2}", riga)
        if ip and mac:
            m = mac.group(0).replace("-", ":").lower()
            m = ":".join(p.zfill(2) for p in m.split(":"))
            if m not in ("ff:ff:ff:ff:ff:ff",) and not m.startswith("01:00:5e"):
                voci[ip.group(1)] = m
    return voci


# ---------------------------------------------------------------- scansione completa

class Scansione:
    def __init__(self, cartella_report):
        self.cartella = cartella_report
        self.lock = threading.Lock()
        self.thread = None
        self.stato = "ferma"
        self.progresso = 0
        self.fase = ""
        self.log = []
        self.report = None
        self.file_report = None

    def _log(self, msg):
        with self.lock:
            self.log.append(time.strftime("%H:%M:%S ") + msg)
            self.log = self.log[-200:]

    def _avanza(self, progresso, fase):
        with self.lock:
            self.progresso = progresso
            self.fase = fase
        self._log(fase)

    def in_corso(self):
        return self.stato == "in corso"

    def avvia(self, ip_camere=None, approfondita=False):
        if self.in_corso():
            return False
        self.stato = "in corso"
        self.progresso = 0
        self.log = []
        self.report = None
        self.file_report = None
        self.thread = threading.Thread(target=self._esegui, args=(ip_camere or [], approfondita), daemon=True)
        self.thread.start()
        return True

    def riepilogo(self):
        with self.lock:
            return {
                "stato": self.stato,
                "progresso": self.progresso,
                "fase": self.fase,
                "log": list(self.log[-40:]),
                "report": self.report,
                "file_report": os.path.basename(self.file_report) if self.file_report else None,
            }

    def _esegui(self, ip_camere, approfondita):
        try:
            self._esegui_davvero(ip_camere, approfondita)
            self.stato = "finita"
        except Exception as e:  # noqa: BLE001 - la scansione non deve far cadere il server
            self._log("Errore: %r" % e)
            self.stato = "errore"

    def _esegui_davvero(self, ip_camere, approfondita):
        inizio = time.time()
        report = {
            "versione_report": 1,
            "data": time.strftime("%Y-%m-%d %H:%M:%S"),
            "sistema": "%s %s (%s)" % (platform.system(), platform.release(), platform.machine()),
            "python": platform.python_version(),
            "ip_camere_indicati": ip_camere,
            "approfondita": approfondita,
        }

        self._avanza(2, "Interfacce di rete")
        locali = ip_locali()
        report["ip_locali"] = locali
        reti = sorted({str(ipaddress.ip_network(ip + "/24", strict=False)) for ip in locali})
        report["reti"] = reti
        self._log("IP di questo computer: %s" % (", ".join(locali) or "nessuno"))

        self._avanza(8, "Bonjour/mDNS: chiedo chi c'e' in rete")
        try:
            report["mdns"] = scopri_mdns(locali, self._log)
            self._log("mDNS: %d servizi da %d dispositivi" % (len(report["mdns"]["servizi"]), len(report["mdns"]["risponditori"])))
        except OSError as e:
            report["mdns"] = {"errore": str(e)}
            self._log("mDNS non disponibile: %s" % e)

        self._avanza(20, "SSDP/UPnP")
        try:
            report["ssdp"] = scopri_ssdp(locali)
            self._log("SSDP: %d risposte" % len(report["ssdp"]["risposte"]))
        except OSError as e:
            report["ssdp"] = {"errore": str(e)}

        self._avanza(28, "Cerco i dispositivi sulla rete (porte comuni)")
        host = {}
        bersagli = []
        for rete in reti:
            for ip in ipaddress.ip_network(rete).hosts():
                for porta in PORTE_RAPIDE:
                    bersagli.append((str(ip), porta))
        for ip in ip_camere:
            for porta in PORTE_RAPIDE:
                bersagli.append((ip, porta))
        random.shuffle(bersagli)
        fatti = 0
        with concurrent.futures.ThreadPoolExecutor(max_workers=160) as ex:
            futuri = {ex.submit(prova_porta, ip, porta): (ip, porta) for ip, porta in bersagli}
            for f in concurrent.futures.as_completed(futuri):
                ip, porta = futuri[f]
                esito = f.result()
                if esito:
                    voce = host.setdefault(ip, {"ip": ip, "porte_aperte": [], "nomi": []})
                    if esito == "aperta":
                        voce["porte_aperte"].append(porta)
                fatti += 1
                if fatti % 500 == 0:
                    with self.lock:
                        self.progresso = 28 + int(32 * fatti / max(1, len(bersagli)))
        self._log("Dispositivi che rispondono: %d" % len(host))

        self._avanza(62, "Tabella ARP (indirizzi MAC)")
        arp = tabella_arp()
        report["arp"] = arp
        for ip, mac in arp.items():
            if any(ipaddress.ip_address(ip) in ipaddress.ip_network(r) for r in reti):
                host.setdefault(ip, {"ip": ip, "porte_aperte": [], "nomi": []})["mac"] = mac
        for v in host.values():
            v.setdefault("mac", arp.get(v["ip"]))

        # Nomi dai servizi mDNS e da SSDP
        servizi = report.get("mdns", {}).get("servizi", []) if isinstance(report.get("mdns"), dict) else []
        for s in servizi:
            for ip in s["ip"]:
                v = host.setdefault(ip, {"ip": ip, "porte_aperte": [], "nomi": [], "mac": arp.get(ip)})
                for n in (s["istanza"], s["host"]):
                    if n and n not in v["nomi"]:
                        v["nomi"].append(n)
        for r in report.get("ssdp", {}).get("risposte", []) if isinstance(report.get("ssdp"), dict) else []:
            v = host.setdefault(r["ip"], {"ip": r["ip"], "porte_aperte": [], "nomi": [], "mac": arp.get(r["ip"])})
            desc = report["ssdp"]["descrizioni"].get(r["intestazioni"].get("location", ""), {})
            for chiave in ("friendlyName", "manufacturer", "modelName"):
                if desc.get(chiave) and desc[chiave] not in v["nomi"]:
                    v["nomi"].append(desc[chiave])
            server = r["intestazioni"].get("server")
            if server and server not in v["nomi"]:
                v["nomi"].append(server)

        for v in host.values():
            v["porte_aperte"] = sorted(set(v["porte_aperte"]))
            testo = " ".join(v["nomi"]).lower()
            mac = (v.get("mac") or "").lower()
            v["mac_mevo"] = any(mac.startswith(o) for o in OUI_MEVO)
            v["sembra_mevo"] = (any(p in testo for p in PAROLE_MEVO)
                                or v["ip"] in ip_camere or v["mac_mevo"])
            v["e_questo_computer"] = v["ip"] in locali

        # Una camera annuncia il servizio di controllo _ls-cameraman._tcp: marcala come Mevo certa.
        for s in servizi:
            if "_ls-cameraman._tcp" in s["tipo"]:
                for ip in s["ip"]:
                    if ip in host:
                        host[ip]["sembra_mevo"] = True
                        host[ip].setdefault("mevo_porta_controllo", s["porta"])

        candidati = [ip for ip, v in host.items() if v["sembra_mevo"]]
        for ip in ip_camere:
            if ip not in candidati:
                candidati.append(ip)
        report["candidati_mevo"] = candidati
        self._log("Possibili Mevo: %s" % (", ".join(candidati) or "nessuna riconosciuta dal nome"))

        if approfondita and candidati:
            porte_tutte = list(range(1, 65536))
            for n, ip in enumerate(candidati):
                self._avanza(65 + int(25 * n / len(candidati)), "Scansione completa delle porte TCP di %s (circa 1 minuto)" % ip)
                aperte = []
                with concurrent.futures.ThreadPoolExecutor(max_workers=300) as ex:
                    for porta, esito in zip(porte_tutte, ex.map(lambda p: prova_porta(ip, p, 0.4), porte_tutte)):
                        if esito == "aperta":
                            aperte.append(porta)
                v = host.setdefault(ip, {"ip": ip, "porte_aperte": [], "nomi": [], "mac": arp.get(ip)})
                v["porte_aperte"] = sorted(set(v["porte_aperte"]) | set(aperte))
                v["scansione_completa"] = True
                self._log("%s: porte TCP aperte %s" % (ip, v["porte_aperte"]))

        self._avanza(90, "Sonde sulle porte aperte delle possibili Mevo")
        da_sondare = [(ip, p) for ip in candidati for p in host.get(ip, {}).get("porte_aperte", [])]
        with concurrent.futures.ThreadPoolExecutor(max_workers=16) as ex:
            sonde = list(ex.map(lambda t: (t[0], sonda_porta(*t)), da_sondare))
        for ip, s in sonde:
            host[ip].setdefault("sonde", []).append(s)

        report["host"] = sorted(host.values(), key=lambda v: tuple(int(x) for x in v["ip"].split(".")))
        report["durata_secondi"] = round(time.time() - inizio, 1)

        os.makedirs(self.cartella, exist_ok=True)
        nome = os.path.join(self.cartella, "scansione-%s.json" % time.strftime("%Y%m%d-%H%M%S"))
        with open(nome, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
        with self.lock:
            self.report = report
            self.file_report = nome
            self.progresso = 100
            self.fase = "Finita in %s secondi" % report["durata_secondi"]
        self._log("Report salvato: %s" % os.path.basename(nome))


if __name__ == "__main__":
    import sys
    sc = Scansione(os.path.join(os.path.dirname(os.path.abspath(__file__)), "dati", "scansioni"))
    sc.avvia(sys.argv[1:], approfondita=False)
    while sc.in_corso():
        time.sleep(1)
        r = sc.riepilogo()
        print("%3d%% %s" % (r["progresso"], r["fase"]))
    print(json.dumps(sc.riepilogo()["report"], indent=2, ensure_ascii=False)[:3000])
