#!/usr/bin/env python3
"""Host simulation for leonida1423d (the on-console daemon) - runs on the build machine, no PS5.

    python3 sim_test.py <daemon_host_binary> <temp_workdir> <sha_slide1> <sha_slide2>

Starts three mock services on 127.0.0.1 that speak the real wire protocols:
  * ps5debug-NG (port 744): proclist / proc_title / maps / readmem / writemem
  * elfldr (port 9021): receives the rebuilt loader ELF
  * Payload Manager (port 8084): POST /process_kill?pid=N
then drives the daemon through: GTA VI launch -> early VI-Patches + Close Game bypass ->
loader rebuilt+sent -> menu-open patches -> loader dies (re-arm) -> game closed and relaunched
with a new ASLR base and a stale loader to kill.

The two sha256 values are the outputs of build_loader.build(slide) for the two bases used here
(base 0x350bc000 -> slide 0x34cbc000, base 0x602dc000 -> slide 0x5fedc000): the daemon must
produce the exact same loader bytes as the Python pipeline.
"""
import hashlib
import os
import socket
import struct
import subprocess
import sys
import threading
import time

BIN = sys.argv[1]
WORK = sys.argv[2]
HASH_SLIDE1 = sys.argv[3]
HASH_SLIDE2 = sys.argv[4]

GAME_BASE = 0x400000
DTOR_VAS = (0x91eba10, 0x91ea200)
DTOR_PATCH = bytes.fromhex("c60701c3")
CLOSE_FIX_VA = 0x69742C0
CLOSE_FIX_OLD = bytes.fromhex("488d9d54feffff")
CLOSE_FIX_NEW = bytes.fromhex("31dbe949040000")
LOADER_SHA = "c9742632003c7fa05a2c5fd17c2bd7265b35b3653144b91c15c639babd41abbc"


class State:
    def __init__(self):
        self.lock = threading.Lock()
        self.procs = [[55, "SceSysCore.elf"], [83, "kstuff.elf"], [84, "shadowmountplus.elf"], [88, "ps5debug.elf"]]
        self.titles = {}
        self.bases = {}
        self.mem = {}
        self.writes = []
        self.elfs = []
        self.killed = []
        self.next_pid = 4300


STATE = State()


def recvn(c, n):
    b = b""
    while len(b) < n:
        d = c.recv(n - len(b))
        if not d:
            raise EOFError("short read")
        b += d
    return b


def serve(port, handler):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("127.0.0.1", port))
    s.listen(16)

    def loop():
        while True:
            c, _ = s.accept()
            try:
                handler(c)
            except Exception as e:  # noqa: BLE001
                print("mock handler error on port %d: %r" % (port, e))
            finally:
                try:
                    c.close()
                except OSError:
                    pass

    threading.Thread(target=loop, daemon=True).start()


def pd_handler(c):
    magic, cmd, blen = struct.unpack("<III", recvn(c, 12))
    assert magic == 0xFFAABBCC
    body = recvn(c, blen) if blen else b""
    if cmd == 0xBDAA0001:  # proclist
        with STATE.lock:
            procs = list(STATE.procs)
        out = struct.pack("<II", 0x80000000, len(procs))
        for pid, name in procs:
            out += struct.pack("<32sI", name.encode()[:32].ljust(32, b"\0"), pid)
        c.sendall(out)
    elif cmd == 0xBDAA000A:  # proc_title
        pid, = struct.unpack("<I", body[:4])
        with STATE.lock:
            title = STATE.titles.get(pid)
        data = ("pid %d, title %s, build 01.002.001 ok" % (pid, title or "PPSA00000")).encode().ljust(160, b"\0")
        c.sendall(struct.pack("<II", 0x80000000, len(data)) + data)
    elif cmd == 0xBDAA0004:  # maps
        pid, = struct.unpack("<I", body[:4])
        with STATE.lock:
            base = STATE.bases.get(pid)
        entries = []
        if base is not None:
            entries.append((b"executable", base))
            entries.append((b"r--", base + 0x5000000))
        out = struct.pack("<II", 0x80000000, len(entries))
        for nm, addr in entries:
            e = bytearray(58)
            e[0:len(nm)] = nm
            struct.pack_into("<Q", e, 0x20, addr)
            out += bytes(e)
        c.sendall(out)
    elif cmd == 0xBDAA0002:  # readmem
        pid, addr, size = struct.unpack("<IQI", body[:16])
        with STATE.lock:
            data = bytes(STATE.mem.get(addr + i, 0) for i in range(size))
        c.sendall(struct.pack("<I", 0x80000000) + data)
    elif cmd == 0xBDAA0003:  # writemem
        pid, addr, size = struct.unpack("<IQI", body[:16])
        c.sendall(struct.pack("<I", 0x80000000))
        data = recvn(c, size)
        with STATE.lock:
            STATE.writes.append((pid, addr, data))
            for i, b in enumerate(data):
                STATE.mem[addr + i] = b
        c.sendall(struct.pack("<I", 0x80000000))
    else:
        raise AssertionError("unknown ps5debug cmd %#x" % cmd)


def elfldr_handler(c):
    data = b""
    while True:
        d = c.recv(1 << 20)
        if not d:
            break
        data += d
    with STATE.lock:
        STATE.elfs.append(data)
        pid = STATE.next_pid
        STATE.next_pid += 1
        STATE.procs.append([pid, "payload.elf"])
        STATE.titles[pid] = None
    c.sendall(b"ok\n")


def pm_handler(c):
    req = b""
    while b"\r\n\r\n" not in req:
        d = c.recv(4096)
        if not d:
            break
        req += d
    line = req.split(b"\r\n", 1)[0].decode()
    parts = line.split()
    ok = len(parts) >= 2 and parts[0] == "POST" and "/process_kill?pid=" in parts[1]
    if ok:
        pid = int(parts[1].split("pid=")[1].split("&")[0])
        with STATE.lock:
            STATE.killed.append(pid)
            STATE.procs = [p for p in STATE.procs if p[0] != pid]
        c.sendall(b"HTTP/1.0 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
    else:
        c.sendall(b"HTTP/1.0 400 Bad Request\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")


def wait_for(pred, timeout, what):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if pred():
            return
        time.sleep(0.1)
    raise AssertionError("timeout waiting for: " + what)


def logtext():
    try:
        return open(os.path.join(WORK, "daemon.log"), "r", errors="replace").read()
    except OSError:
        return ""


def main():
    assert os.path.exists(os.path.join(WORK, "LeonidaLoader_v0.7.1.elf")), "source loader missing in workdir"
    src = open(os.path.join(WORK, "LeonidaLoader_v0.7.1.elf"), "rb").read()
    assert hashlib.sha256(src).hexdigest() == LOADER_SHA, "workdir source is not the official loader"

    serve(744, pd_handler)
    serve(9021, elfldr_handler)
    serve(8084, pm_handler)

    proc = subprocess.Popen([BIN], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        wait_for(lambda: "waiting for GTA VI" in logtext(), 10, "daemon ready")
        print("[sim] daemon is up, waiting for GTA VI")

        # ---- launch 1: base 0x350bc000 -> slide 0x34cbc000 ----
        slide1 = 0x350bc000 - GAME_BASE
        with STATE.lock:
            STATE.mem.update({CLOSE_FIX_VA + slide1 + i: b for i, b in enumerate(CLOSE_FIX_OLD)})
            STATE.procs.append([4242, "eboot.bin"])
            STATE.titles[4242] = "PPSA38500"
            STATE.bases[4242] = 0x350bc000
        wait_for(lambda: len(STATE.elfs) >= 1, 40, "first rebuilt loader")
        h1 = hashlib.sha256(STATE.elfs[0]).hexdigest()
        assert h1 == HASH_SLIDE1, "loader sha mismatch: %s != %s" % (h1, HASH_SLIDE1)
        print("[sim] launch 1: rebuilt loader bytes match the Python pipeline (%s...)" % h1[:16])

        wait_for(lambda: any(a == DTOR_VAS[0] + slide1 and d == DTOR_PATCH for _, a, d in STATE.writes), 30,
                 "menu-open destructor patch")
        with STATE.lock:
            w1 = [w for w in STATE.writes if w[0] == 4242]
        closes = [w for w in w1 if w[1] == CLOSE_FIX_VA + slide1]
        assert closes and closes[0][2] == CLOSE_FIX_NEW, "close-game bypass was not written"
        vip = [w for w in w1 if w[1] != CLOSE_FIX_VA + slide1 and w[1] not in (DTOR_VAS[0] + slide1, DTOR_VAS[1] + slide1)]
        assert len(vip) == 19, "expected 19 early VI-patch writes, got %d" % len(vip)
        txt = logtext()
        assert "early VI-patches written (mask 0x2301040): idx 6 1/1, idx 12 9/9, idx 20 2/2, idx 21 7/7" in txt, txt[-2000:]
        assert "menu-open patch @ %#x: ok" % (DTOR_VAS[1] + slide1) in txt
        print("[sim] launch 1: VI-patches (%d records) + close-game bypass + menu-open patches applied" % len(vip))

        # ---- loader dies while GTA VI is still open -> re-arm (up to 3) ----
        with STATE.lock:
            STATE.procs = [p for p in STATE.procs if p[1] != "payload.elf"]
        wait_for(lambda: len(STATE.elfs) >= 2, 20, "re-sent loader after the loader died")
        assert hashlib.sha256(STATE.elfs[1]).hexdigest() == HASH_SLIDE1
        assert "sending it again (1/3)" in logtext()
        print("[sim] loader death detected and the loader was re-sent")

        # ---- GTA VI closed, then relaunched with a new ASLR base and a stale loader ----
        with STATE.lock:
            STATE.procs = [p for p in STATE.procs if p[0] != 4242]
        wait_for(lambda: "GTA VI closed" in logtext(), 10, "game closed detection")
        slide2 = 0x602dc000 - GAME_BASE
        with STATE.lock:
            stale = [p[0] for p in STATE.procs if p[1] == "payload.elf"]
            assert stale, "expected a stale loader process"
            STATE.mem.update({CLOSE_FIX_VA + slide2 + i: b for i, b in enumerate(CLOSE_FIX_OLD)})
            STATE.procs.append([5000, "eboot.bin"])
            STATE.titles[5000] = "PPSA38500"
            STATE.bases[5000] = 0x602dc000
        wait_for(lambda: len(STATE.elfs) >= 3, 40, "loader for the relaunch")
        h3 = hashlib.sha256(STATE.elfs[2]).hexdigest()
        assert h3 == HASH_SLIDE2, "relaunch loader sha mismatch: %s != %s" % (h3, HASH_SLIDE2)
        assert sorted(STATE.killed) == sorted(stale), "stale loader was not killed: %r %r" % (STATE.killed, stale)
        wait_for(lambda: any(a == DTOR_VAS[0] + slide2 and d == DTOR_PATCH for _, a, d in STATE.writes), 30,
                 "menu-open patch for the relaunch")
        print("[sim] relaunch: stale loader killed, loader rebuilt for the new base, menu-open patched")
        print("[sim] SIM PASS")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    main()
