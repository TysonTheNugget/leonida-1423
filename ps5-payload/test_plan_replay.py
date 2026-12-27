#!/usr/bin/env python3
"""Check that the recorded rebase plan reproduces build_loader.build() byte for byte.

    python test_plan_replay.py

build_loader.build(slide, record=True) records every edit as a plan (plan_data.h embeds it in the
on-console daemon). This test replays the plan in Python for several slides and compares the
result with the pipeline output: the daemon (C, plan_apply.c) is verified against the same plan
by test_plan_apply.c / sim/run_sim.sh.
"""
import hashlib
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)
import build_loader as B  # noqa: E402

SLIDES = (0, 0x12345000, 0x1FE80000, 0x34CBC000, 0x5FEDC000)


def replay(src, plan, slide):
    d = bytearray(src)
    assert plan[:8] == B.PLAN_MAGIC
    assert hashlib.sha256(plan[:-32]).digest() == plan[-32:], "plan footer sha mismatch"
    p = 12
    n, = struct.unpack_from("<I", plan, 8)
    for _ in range(n):
        k = plan[p]
        p += 1
        if k == B.PLAN_ABS:
            off, ln = struct.unpack_from("<II", plan, p)
            p += 8
            d[off:off + ln] = plan[p:p + ln]
            p += ln
        elif k in (B.PLAN_ADD32, B.PLAN_SUB32):
            off, base = struct.unpack_from("<II", plan, p)
            p += 8
            v = (base + slide) & 0xFFFFFFFF if k == B.PLAN_ADD32 else (base - slide) & 0xFFFFFFFF
            struct.pack_into("<I", d, off, v)
        elif k == B.PLAN_ADD64:
            off, base = struct.unpack_from("<IQ", plan, p)
            p += 12
            struct.pack_into("<Q", d, off, (base + slide) & 0xFFFFFFFFFFFFFFFF)
        elif k == B.PLAN_SEAL:
            digest_fo, hash_fo, hash_len, blob_fo, salt, plen = struct.unpack_from("<IIIIII", plan, p)
            p += 24
            plain = plan[p:p + plen]
            p += plen
            digest = hashlib.sha256(bytes(d[hash_fo:hash_fo + hash_len])).digest()
            d[digest_fo:digest_fo + 32] = digest
            ks = b"".join(hashlib.sha256(digest + struct.pack("<II", k2, salt)).digest() for k2 in range(4))
            d[blob_fo:blob_fo + plen] = bytes(x ^ y for x, y in zip(plain, ks))
        else:
            raise AssertionError(k)
    assert p + 32 == len(plan), (p, len(plan))
    return bytes(d)


def main():
    src = open(B.SRC, "rb").read()
    for slide in SLIDES:
        built, counts = B.build(slide, True, record=True)
        plan = counts["plan"]
        replayed = replay(src, plan, slide)
        assert replayed == built, "plan replay mismatch at slide %#x" % slide
        print("slide %#010x ok (sha256 %s...)" % (slide, hashlib.sha256(built).hexdigest()[:16]))
    print("plan replay test passed")


if __name__ == "__main__":
    main()
