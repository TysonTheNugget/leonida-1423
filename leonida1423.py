#!/usr/bin/env python3
"""Leonida Menu v0.7.1 - PS5 firmware 14.23 launcher.

On firmware 14.23 GTA VI (eboot.bin) is loaded at a random base address on every
launch (ASLR), so the Leonida loader + embedded menu have to be rebased to that
base for each launch. This tool does the per-launch half and can be left running:

  1. find GTA VI (eboot.bin) through ps5debug-NG (:744)
  2. read its executable mapping -> slide = base - 0x400000
  3. build the 14.23-patched LeonidaLoader ELF for that slide (build_loader.py)
  4. send it to the console's elfldr (:9021)
  5. apply the two live patches the menu needs (destructor stubs at 0x91eba10 / 0x91ea200)
  6. print the tail of /data/leonida/logs/loader.log when ftpsrv (:2121) is reachable

Usage:
    pip install -r requirements.txt
    python leonida1423.py --ps5 192.168.1.50
    (leave it running; launch GTA VI and load into Story Mode)

Prereqs on the PS5: FW 14.23 + ElNino, kstuff (ElKerninoStuff 0.1.1+),
ps5debug-NG-14.23.elf running (:744), GTA VI PPSA38500 v01.002.001 installed.
See README.md.
"""
import argparse
import ftplib
import hashlib
import io
import os
import re
import socket
import struct
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from build_loader import build, vi_patch_groups  # noqa: E402

PROCD_PORT = 744
ELFLDR_PORT = 9021
PM_PORT = 8084
FTP_PORT = 2121
GAME_BASE = 0x400000
GTA_TITLE_ID = "PPSA38500"
DTOR_PATCH = bytes.fromhex("c60701c3")  # mov byte [rdi], 1 ; ret
DTOR_VAS = (0x91eba10, 0x91ea200)


def recvn(s, n, timeout=4.0):
    s.settimeout(timeout)
    buf = b""
    while len(buf) < n:
        c = s.recv(n - len(buf))
        if not c:
            break
        buf += c
    return buf


def pd(host, cmd, body=b"", timeout=3.0):
    with socket.create_connection((host, PROCD_PORT), timeout=4) as s:
        s.sendall(struct.pack("<III", 0xFFAABBCC, cmd, len(body)) + body)
        s.settimeout(timeout)
        buf = b""
        try:
            while True:
                c = s.recv(65536)
                if not c:
                    break
                buf += c
        except socket.timeout:
            pass
    return buf


def proclist(host):
    d = pd(host, 0xBDAA0001)
    if len(d) < 8:
        raise OSError("ps5debug returned no process list")
    _, num = struct.unpack("<II", d[:8])
    out = []
    for i in range(num):
        nm, pid = struct.unpack("<32sI", d[8 + i * 36:8 + i * 36 + 36])
        out.append((pid, nm.split(b"\0")[0].decode("utf-8", "replace")))
    return out


def proc_title(host, pid):
    """Return the title id of a process (e.g. PPSA38500) from ps5debug's process info.

    Every PS5 app/game runs as an "eboot.bin" process, so the name alone cannot tell
    GTA VI from anything else that happens to be open. Unknown -> None.
    """
    try:
        d = pd(host, 0xBDAA000A, struct.pack("<I", pid), timeout=2.0)
    except OSError:
        return None
    if len(d) < 8 + 120:
        return None
    m = re.search(rb"(PPSA\d{5}|CUSA\d{5})", d[8:8 + 184])
    return m.group(1).decode("ascii") if m else None


def maps(host, pid):
    d = pd(host, 0xBDAA0004, struct.pack("<I", pid), timeout=4.0)
    if len(d) < 8:
        return []
    cnt = struct.unpack("<I", d[4:8])[0]
    data = d[8:8 + cnt * 58]
    return [(struct.unpack_from("<QQ", data, i * 58 + 0x20), data[i * 58:(i + 1) * 58]) for i in range(cnt)]


def writemem(host, pid, addr, data):
    s = socket.create_connection((host, PROCD_PORT), timeout=5)
    body = struct.pack("<IQI", pid, addr, len(data))
    s.sendall(struct.pack("<III", 0xFFAABBCC, 0xBDAA0003, len(body)) + body)
    st1 = recvn(s, 4)
    ok = len(st1) == 4 and struct.unpack("<I", st1)[0] == 0x80000000
    if ok:
        s.sendall(data)
        st2 = recvn(s, 4)
        ok = len(st2) == 4 and struct.unpack("<I", st2)[0] == 0x80000000
    s.close()
    return ok


def send_loader(host, data):
    s = socket.create_connection((host, ELFLDR_PORT), timeout=10)
    s.sendall(data)
    s.shutdown(socket.SHUT_WR)
    s.settimeout(2)
    try:
        s.recv(64)
    except Exception:
        pass
    s.close()


def find_base(host, pid):
    ex = [rng for rng, e in maps(host, pid) if e[:32].split(b"\0")[0] == b"executable"]
    if not ex:
        return None
    return min(a for a, _ in ex)


def pm_kill(host, pid):
    # Payload Manager rejects a POST that has no Origin header ("Mutation origin ... rejected"),
    # so send the request like the web UI does.
    try:
        s = socket.create_connection((host, PM_PORT), timeout=5)
        req = ("POST /process_kill?pid=%d HTTP/1.0\r\nHost: %s:%d\r\n"
               "Origin: http://%s:%d\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
               % (pid, host, PM_PORT, host, PM_PORT))
        s.sendall(req.encode())
        s.settimeout(5)
        buf = b""
        try:
            while True:
                c = s.recv(4096)
                if not c:
                    break
                buf += c
        except socket.timeout:
            pass
        s.close()
        text = buf.decode("utf-8", "replace")
        head = text.split("\r\n", 1)[0]
        return (" 200 " in head + " " or head.endswith("200 OK")), head[:80]
    except Exception as e:
        return False, str(e)


def tail_log(host, name="loader.log", lines=12):
    try:
        f = ftplib.FTP()
        f.connect(host, FTP_PORT, timeout=6)
        f.login()
        b = io.BytesIO()
        f.retrbinary("RETR /data/leonida/logs/" + name, b.write)
        f.quit()
        return b.getvalue().decode("utf-8", "replace").splitlines()[-lines:]
    except Exception:
        return None


def patch_menu_open(host, pid, slide):
    for va in DTOR_VAS:
        ok = writemem(host, pid, va + slide, DTOR_PATCH)
        print("[*] menu-open patch @ %#x: %s" % (va + slide, "ok" if ok else "FAILED"))


# VI-Patches marked "(restart)" in the menu (resolution 1080p/720p, PS5 Pro preset, ultrawide,
# skip intro logos) are applied by the loader only when it is already running before GTA VI starts.
# This tool only learns the launch base after GTA VI appears, so those writes were never done
# ("skip intro logos" did nothing on 14.23). Apply them from the PC as soon as the new process is
# seen, before building/sending the loader. Indices are the loader's VI-Patch table order.
VIPATCH_RESTART_IDX = (14, 15, 16, 17, 18, 19, 20)
_VIPATCH_GROUPS = None


def read_vipatch_mask(host):
    try:
        f = ftplib.FTP()
        f.connect(host, FTP_PORT, timeout=5)
        f.login()
        b = io.BytesIO()
        f.retrbinary("RETR /data/leonida/config/vipatch.cfg", b.write)
        f.quit()
        s = b.getvalue().decode("ascii", "replace").strip()
        return int(s, 16) if s else 0
    except Exception:
        return None


def apply_restart_vipatches(host, pid, slide):
    """Write the enabled "(restart)" VI-Patches into the just-launched game (before the loader)."""
    global _VIPATCH_GROUPS
    mask = read_vipatch_mask(host)
    if not mask:
        return []
    if _VIPATCH_GROUPS is None:
        _VIPATCH_GROUPS = vi_patch_groups()
    done = []
    for i in VIPATCH_RESTART_IDX:
        if not (mask & (1 << i)):
            continue
        ok = 0
        total = 0
        for addr, new, _old in _VIPATCH_GROUPS[i]:
            if not new:
                continue
            total += 1
            if writemem(host, pid, addr + slide, new):
                ok += 1
        done.append((i, ok, total))
    return done


def attach(host, pid, out_path, show_log=True):
    base = find_base(host, pid)
    if base is None:
        print("[!] game pid %d: executable mapping not found yet" % pid)
        return False
    slide = base - GAME_BASE
    if not (0 <= slide < 0x80000000):
        print("[!] unexpected game base %#x (slide %#x)" % (base, slide))
        return False
    print("[*] GTA VI pid %d: base %#x, slide %#x" % (pid, base, slide))
    try:
        early = apply_restart_vipatches(host, pid, slide)
        if early:
            print("[*] restart VI-patches applied early: " + ", ".join(
                "idx %d %d/%d" % d for d in early))
    except Exception as e:
        print("[!] early VI-patches failed: %s" % e)
    t0 = time.time()
    data, _ = build(slide, True, out_path)
    print("[*] loader built for this launch: %s (%d bytes, sha256 %s) in %.1fs"
          % (os.path.basename(out_path), len(data), hashlib.sha256(data).hexdigest()[:16], time.time() - t0))
    send_loader(host, data)
    print("[*] loader sent to elfldr :%d" % ELFLDR_PORT)
    time.sleep(4)
    patch_menu_open(host, pid, slide)
    if show_log:
        time.sleep(3)
        tl = tail_log(host)
        if tl:
            print("[*] loader.log tail:")
            for line in tl:
                print("    " + line)
        else:
            print("[*] (ftpsrv :%d not reachable - skipping the log tail)" % FTP_PORT)
    return True


def main(argv=None):
    ap = argparse.ArgumentParser(description="Leonida Menu v0.7.1 launcher for PS5 firmware 14.23")
    ap.add_argument("--ps5", required=True, help="PS5 IP address (needs ps5debug :744 and elfldr :9021)")
    ap.add_argument("--out", default=os.path.join(HERE, "LeonidaLoader_14.23.elf"),
                    help="where to write the built loader ELF (default: next to this script)")
    ap.add_argument("--timeout", type=int, default=0, help="stop after N seconds (default 0 = keep watching)")
    ap.add_argument("--once", action="store_true", help="handle the current game (if any) and exit")
    ap.add_argument("--force", action="store_true", help="send the loader even if a loader (payload.elf) is already running")
    ap.add_argument("--no-log", action="store_true", help="don't print the loader log tail after attaching")
    a = ap.parse_args(argv)
    host = a.ps5

    print("[*] PS5: %s   ps5debug :%d   elfldr :%d" % (host, PROCD_PORT, ELFLDR_PORT))
    deadline = time.time() + a.timeout if a.timeout > 0 else None
    last_pid = None
    last_other = None
    offline = False
    handled_once = False
    wait_announced = False

    while True:
        if deadline and time.time() > deadline:
            print("[*] timeout reached, exiting")
            return 0
        try:
            procs = proclist(host)
            offline = False
        except OSError as e:
            if not offline:
                print("[!] cannot reach ps5debug on %s:%d (%s)" % (host, PROCD_PORT, e))
                print("    Load ps5debug-NG-14.23.elf on the PS5 (Payload Manager or elfldr :%d), then retry." % ELFLDR_PORT)
                offline = True
            time.sleep(3)
            continue

        # Every app on the PS5 is an "eboot.bin" process (BlackBox, Overdrive, games...).
        # Only /system_ex/app/PPSA38500 is GTA VI - ignore every other app so the loader
        # is never sent to the console (and no notification pops up) when it is not needed.
        eb = []
        for p, n in procs:
            if n != "eboot.bin":
                continue
            title = proc_title(host, p)
            if title is None or title == GTA_TITLE_ID:
                eb.append(p)
            elif p != last_other:
                print("[*] ignoring pid %d: %s (not GTA VI) - only %s is handled"
                      % (p, title, GTA_TITLE_ID))
                last_other = p
        pl = [p for p, n in procs if n == "payload.elf"]

        if not eb:
            if last_pid is not None:
                print("[*] GTA VI closed - waiting for the next launch ...")
                last_pid = None
                if a.once:
                    return 0
            elif not handled_once:
                if a.once:
                    print("[!] GTA VI (eboot.bin) is not running - start it and re-run, or run without --once to wait")
                    return 1
                if not wait_announced:
                    print("[*] waiting for GTA VI (eboot.bin) ... launch the game and load into Story Mode")
                    wait_announced = True
            time.sleep(3)
            continue

        pid = eb[0]
        if pid == last_pid:
            time.sleep(2)
            continue

        if pl and not a.force and not handled_once and last_pid is None:
            base = find_base(host, pid)
            slide = (base - GAME_BASE) if base is not None else 0
            print("[*] GTA VI pid %d and a loader (payload.elf pid %d) are already running." % (pid, pl[0]))
            print("    Re-applying the menu-open patches (safe to repeat). If the menu doesn't load,")
            print("    close GTA VI, run this tool first, then launch the game again (or add --force).")
            if base is not None:
                patch_menu_open(host, pid, slide)
            last_pid = pid
            handled_once = True
            if a.once:
                return 0
            time.sleep(2)
            continue

        if pl:
            ok, msg = pm_kill(host, pl[0])
            print("[*] old loader pid %d: %s" % (pl[0], "stopped via Payload Manager" if ok else "could not stop (%s), continuing anyway" % msg))
            time.sleep(1)

        if attach(host, pid, a.out, show_log=not a.no_log):
            last_pid = pid
            handled_once = True
            if a.once:
                return 0
        time.sleep(2)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print()
        sys.exit(0)
