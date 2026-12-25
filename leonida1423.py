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
from build_loader import build, vi_patch_groups, VI_PATCH_N  # noqa: E402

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
    """Send one ps5debug command and read until the socket goes quiet (slow: costs the whole timeout)."""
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


def _pd_conn(host, cmd, body=b""):
    """Open one ps5debug connection, send a command and read the 8-byte reply header.

    ps5debug never closes the socket after a reply, so the old pd() helper had to wait for its
    socket timeout on every call (proclist 3 s, proc_title 2 s, maps 4 s). A detection loop
    iteration could take 6-9 s, and GTA VI calls the intro-logo function ~2 s after its process
    appears - so the early VI-Patch write always missed that window ("Skip intro logos" did
    nothing). Reading the exact reply size (like the 14.23 test probes did) makes every call
    take a few ms instead."""
    s = socket.create_connection((host, PROCD_PORT), timeout=4)
    s.sendall(struct.pack("<III", 0xFFAABBCC, cmd, len(body)) + body)
    head = recvn(s, 8)
    return s, head


def proclist(host):
    s, head = _pd_conn(host, 0xBDAA0001)
    try:
        if len(head) < 8:
            raise OSError("ps5debug returned no process list")
        _, num = struct.unpack("<II", head)
        body = recvn(s, num * 36, timeout=8.0) if 0 < num < 4096 else b""
    finally:
        s.close()
    if len(body) < num * 36:
        raise OSError("ps5debug returned a short process list")
    out = []
    for i in range(num):
        nm, pid = struct.unpack("<32sI", body[i * 36:(i + 1) * 36])
        out.append((pid, nm.split(b"\0")[0].decode("utf-8", "replace")))
    return out


def proc_title(host, pid):
    """Return the title id of a process (e.g. PPSA38500) from ps5debug's process info.

    Every PS5 app/game runs as an "eboot.bin" process, so the name alone cannot tell
    GTA VI from anything else that happens to be open. Unknown -> None.
    """
    try:
        s, head = _pd_conn(host, 0xBDAA000A, struct.pack("<I", pid))
        try:
            if len(head) < 8:
                return None
            n = struct.unpack("<I", head[4:8])[0]
            data = recvn(s, n, timeout=8.0) if 0 < n < 0x10000 else b""
        finally:
            s.close()
    except OSError:
        return None
    if len(data) < 120:
        return None
    m = re.search(rb"(PPSA\d{5}|CUSA\d{5})", data[:184])
    return m.group(1).decode("ascii") if m else None


def maps(host, pid):
    s, head = _pd_conn(host, 0xBDAA0004, struct.pack("<I", pid))
    try:
        if len(head) < 8:
            return []
        cnt = struct.unpack("<I", head[4:8])[0]
        data = recvn(s, cnt * 58, timeout=8.0) if 0 < cnt < 100000 else b""
    finally:
        s.close()
    if len(data) < cnt * 58:
        return []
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


# VI-Patches the menu marks "(restart)" (resolution 1080p/720p, PS5 Pro preset, ultrawide, skip
# intro logos) are only applied by the loader when it was already running before GTA VI started. The
# tool learns the launch base only after the game appears (and then spends ~8 s building the loader),
# so those writes were never done ("skip intro logos" did nothing on 14.23), and "Close game fix" was
# written ~10 s after the launch - after the game had already read it at startup. Apply every enabled
# VI-Patch group from the PC the moment the new process is seen, before building/sending the loader;
# the loader accepts bytes that are already in place. Indices are the loader's VI-Patch table order.
_VIPATCH_GROUPS = None

# Close-game CE-108255-1 fix that is verified on FW 14.xx: the 7-byte SPACECHECK00.dat probe bypass
# from ViceTuner (HSgod/ps5-fpsunlocker-gta6, v2.3.2+, RVA 0x65742c0 -> VA 0x69742c0 / game base 0x400000).
# The VI-Patch "Close game fix" (one byte at 0x69743b2, 0x20 -> 1) was already in memory on 14.23 and
# Close Game still hung with CE-108255-1. kstuff-ng issue #6 (Cd1s, 14.10, 01.002.002) traced it: the game
# mounts SAVEDATA00 read-write ~5 s after launch and the synchronous space-check probe never finishes, so
# the system time out suspending the app (SYSTEM_SUSPEND_BLOCK_TIMEOUT_ASYNC -> CE-108255-1). The working
# fix is this bypass: lea rbx,[rbp-0x1ac] -> xor ebx,ebx ; jmp 0x6974710 (skip the probe -> no mount).
# Context bytes checked against the live 01.002.001 game image: identical to ViceTuner's CLOSE_FIX_CTX.
CLOSE_FIX_VA = 0x69742C0
CLOSE_FIX_OLD = bytes.fromhex("488d9d54feffff")   # lea rbx, [rbp - 0x1ac]
CLOSE_FIX_NEW = bytes.fromhex("31dbe949040000")   # xor ebx, ebx ; jmp 0x6974710
CLOSE_FIX_GROUP = 6                                # VI-Patch bit that switches the close game fix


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


def readmem(host, pid, addr, size):
    s = socket.create_connection((host, PROCD_PORT), timeout=5)
    body = struct.pack("<IQI", pid, addr, size)
    s.sendall(struct.pack("<III", 0xFFAABBCC, 0xBDAA0002, len(body)) + body)
    try:
        st = recvn(s, 4)
        if len(st) != 4 or struct.unpack("<I", st)[0] != 0x80000000:
            return None
        return recvn(s, size, timeout=8.0)
    finally:
        s.close()


def apply_close_game_bypass(host, pid, slide):
    """Write the working Close Game fix (7-byte SPACECHECK00.dat probe bypass) into the just-launched game."""
    cur = readmem(host, pid, CLOSE_FIX_VA + slide, len(CLOSE_FIX_OLD))
    if cur is None:
        return "read FAILED"
    if cur == CLOSE_FIX_NEW:
        return "already in place"
    if cur != CLOSE_FIX_OLD:
        return "other bytes there (%s), not touched" % cur.hex()
    return "applied" if writemem(host, pid, CLOSE_FIX_VA + slide, CLOSE_FIX_NEW) else "write FAILED"


def apply_restart_vipatches(host, pid, slide):
    """Write every enabled VI-Patch group into the just-launched game, as early as possible.

    The loader skips the "(restart)" groups on a late attach and only apply the rest ~10 s after the
    launch; "Close game fix" and "Skip intro logos" are used by the game earlier than that. Writing
    them from the PC the moment the process appears is idempotent - the loader accepts bytes that are
    already in place.
    """
    global _VIPATCH_GROUPS
    mask = read_vipatch_mask(host)
    if not mask:
        return []
    if _VIPATCH_GROUPS is None:
        _VIPATCH_GROUPS = vi_patch_groups()
    done = []
    for i in range(VI_PATCH_N):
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
    if mask & (1 << CLOSE_FIX_GROUP):
        print("[*] close-game bypass (SPACECHECK00.dat probe, VA %#x): %s"
              % (CLOSE_FIX_VA + slide, apply_close_game_bypass(host, pid, slide)))
    return done


def attach(host, pid, out_path, show_log=True):
    base = find_base(host, pid)
    if base is None:
        # the process list can show the new eboot.bin a moment before its executable mapping exists
        for _ in range(60):
            time.sleep(0.1)
            base = find_base(host, pid)
            if base is not None:
                break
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
            print("[*] early VI-patches written at %s: %s" % (time.strftime("%H:%M:%S"), ", ".join(
                "idx %d %d/%d" % d for d in early)))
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
            m = None
            for line in tl:
                mm = re.search(r"pid (\d+), title (\w+)", line)
                if mm:
                    m = mm
            if m and m.group(2) != GTA_TITLE_ID:
                print("[!] the loader attached to pid %s (%s), not GTA VI - another app is open; "
                      "close it, then close GTA VI and let the tool handle a fresh launch"
                      % (m.group(1), m.group(2)))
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
    warned_other = None
    offline = False
    handled_once = False
    rearms = 0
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
        other = []
        for p, n in procs:
            if n != "eboot.bin":
                continue
            title = proc_title(host, p)
            if title is None or title == GTA_TITLE_ID:
                eb.append(p)
            else:
                other.append((p, title))
        for p, title in other:
            if p != last_other:
                print("[*] ignoring pid %d: %s (not GTA VI) - only %s is handled"
                      % (p, title, GTA_TITLE_ID))
                last_other = p
        if eb and other and other != warned_other:
            print("[!] another app is also open (%s). The official loader can attach to that process "
                  "instead of GTA VI (the menu then never loads) - close it before launching GTA VI."
                  % ", ".join("%s pid %d" % (t, p) for p, t in other))
            warned_other = list(other)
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
            time.sleep(0.1)
            continue

        pid = eb[0]
        if pid == last_pid:
            # The loader (payload.elf) talks to ps5debug itself while it sets the menu up. Poll gently so the
            # tool's own ps5debug connections are not racing it (the first 0.1 s poll run on 2026-12-25 19:30
            # saw the loader die with exit 14 "could not make the menu code executable (ps5debug PROTECT
            # failed)"; re-sending it with nothing else polling ps5debug loaded the menu at once).
            # If the loader exited while GTA VI is still open, send it again (max 3 tries per launch).
            if not pl and rearms < 3 and not a.once:
                rearms += 1
                print("[*] %s - the loader is not running while GTA VI is still open, sending it again (%d/3)"
                      % (time.strftime("%H:%M:%S"), rearms))
                attach(host, pid, a.out, show_log=not a.no_log)
            time.sleep(2.0)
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
            rearms = 0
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
            rearms = 0
            if a.once:
                return 0
        time.sleep(0.5)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print()
        sys.exit(0)
