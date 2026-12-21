#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Sonda per capire se le camere Mevo Start espongono i file della SD via rete.

Prova HTTP (80), HTTPS (443) e RPC/NFS (111); annota 38000/38001.
Solo libreria standard. Da eseguire sul Mac (stessa rete delle camere).

Uso:   python3 sonda-sd.py [ip ...]        default: 192.168.1.47/48/49
Stampa un report JSON e prova a salvarlo accanto allo script.
"""
import sys, socket, ssl, json, subprocess, datetime, os

IP_DEFAULT = ["192.168.1.47", "192.168.1.48", "192.168.1.49"]
PATHS = ["/", "/index.html", "/info", "/status", "/api", "/api/recordings",
         "/recordings", "/recordings/", "/media", "/media/", "/clips", "/clips/",
         "/files", "/files/", "/sd", "/sdcard", "/storage", "/mnt", "/DCIM", "/DCIM/",
         "/video", "/videos", "/mevo", "/cgi-bin/"]
MEDIA_EXT = (".mp4", ".mov", ".mkv", ".h264", ".ts", ".avi", ".lrv", ".thm")
TIMEOUT = 4


def porta_aperta(ip, porta, t=2.0):
    try:
        with socket.create_connection((ip, porta), t):
            return True
    except OSError:
        return False


def http_get(ip, porta, path, tls=False):
    """GET minimale a mano. Ritorna (status, headers, body_snippet_bytes)."""
    try:
        raw = socket.create_connection((ip, porta), TIMEOUT)
    except OSError as e:
        return None, {}, ("connect: %s" % e).encode()
    s = raw
    try:
        if tls:
            ctx = ssl._create_unverified_context()
            s = ctx.wrap_socket(raw, server_hostname=ip)
        req = ("GET %s HTTP/1.1\r\nHost: %s\r\nUser-Agent: MevoRegiaProbe/1\r\n"
               "Accept: */*\r\nConnection: close\r\n\r\n" % (path, ip))
        s.sendall(req.encode())
        s.settimeout(TIMEOUT)
        data = b""
        while len(data) < 65536:
            try:
                chunk = s.recv(4096)
            except socket.timeout:
                break
            if not chunk:
                break
            data += chunk
        head, _, body = data.partition(b"\r\n\r\n")
        lines = head.split(b"\r\n")
        status = lines[0].decode("latin1", "replace") if lines else ""
        headers = {}
        for ln in lines[1:]:
            if b":" in ln:
                k, _, v = ln.partition(b":")
                headers[k.decode("latin1").strip().lower()] = v.decode("latin1").strip()
        return status, headers, body[:2048]
    except ssl.SSLError as e:
        return None, {}, ("ssl: %s" % e).encode()
    except OSError as e:
        return None, {}, ("io: %s" % e).encode()
    finally:
        try:
            s.close()
        except OSError:
            pass


def interessante(status, headers, body):
    txt = body.decode("latin1", "replace").lower()
    fl = []
    if status and (" 200" in status or " 206" in status):
        fl.append("OK")
    if "index of" in txt or ("href=" in txt and status and "200" in status):
        fl.append("LISTING?")
    if any(e in txt for e in MEDIA_EXT):
        fl.append("MEDIA?")
    if headers.get("accept-ranges", "").lower() == "bytes":
        fl.append("RANGES")
    ct = headers.get("content-type", "")
    if ct:
        fl.append("ct=" + ct)
    return fl


def sonda_rpc(ip):
    out = {}
    for cmd in (["rpcinfo", "-p", ip], ["showmount", "-e", ip], ["showmount", "-a", ip]):
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=8)
            out[" ".join(cmd)] = (r.stdout + r.stderr).strip()[:2000]
        except FileNotFoundError:
            out[" ".join(cmd)] = "(comando non disponibile)"
        except subprocess.TimeoutExpired:
            out[" ".join(cmd)] = "(timeout)"
        except OSError as e:
            out[" ".join(cmd)] = "(errore: %s)" % e
    return out


def sonda_camera(ip):
    print("\n=== %s ===" % ip)
    rep = {"ip": ip, "porte": {}, "http": {}, "https": {}, "rpc": {}}
    for porta in (80, 443, 111, 38000, 38001):
        rep["porte"][str(porta)] = porta_aperta(ip, porta)
    print("porte aperte:", {k: v for k, v in rep["porte"].items() if v})
    for porta, tls, key in ((80, False, "http"), (443, True, "https")):
        if not rep["porte"].get(str(porta)):
            continue
        for path in PATHS:
            status, headers, body = http_get(ip, porta, path, tls=tls)
            if status is None and not body:
                continue
            fl = interessante(status, headers, body) if status else []
            rec = {"status": status, "flags": fl,
                   "server": headers.get("server", ""),
                   "www_auth": headers.get("www-authenticate", ""),
                   "len": headers.get("content-length", ""),
                   "loc": headers.get("location", ""),
                   "body": body[:220].decode("latin1", "replace")}
            rep[key][path] = rec
            marci = ("200", "206", "401", "403", "301", "302")
            if status and any(c in status for c in marci):
                print("  %-5s %-16s -> %s %s server=%s" % (key, path, status, fl, rec["server"]))
    if rep["porte"].get("111"):
        rep["rpc"] = sonda_rpc(ip)
        for k, v in rep["rpc"].items():
            print("  %s:\n    %s" % (k, v.replace("\n", "\n    ")))
    return rep


def main():
    ips = sys.argv[1:] or IP_DEFAULT
    report = {"quando": datetime.datetime.now().isoformat(timespec="seconds"),
              "camere": [sonda_camera(ip) for ip in ips]}
    try:
        try:
            d = os.path.dirname(os.path.abspath(__file__))
        except NameError:
            d = os.getcwd()
        fn = os.path.join(d, "sonda-sd-" + datetime.datetime.now().strftime("%Y%m%d-%H%M%S") + ".json")
        with open(fn, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2, ensure_ascii=False)
        print("\nReport salvato: %s" % fn)
    except Exception as e:
        print("\n(non salvato: %s)" % e)
    print("\n----- REPORT JSON (copiabile) -----")
    print(json.dumps(report, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
