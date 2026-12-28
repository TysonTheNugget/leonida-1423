"""Leonida Menu v0.7.1 loader -> PS5 firmware 14.23 patch pipeline.

Takes the official, unmodified LeonidaLoader_v0.7.1.elf (AlexZero / goodfeelings.cc)
and produces a loader ELF rebased for a given GTA VI load address (the game gets a
new random base on every launch on 14.23, so a loader has to be built per launch).

    python build_loader.py <slide-hex> [out.elf]

`build(slide)` is imported by leonida1423.py.
"""
import os, struct, sys, io, hashlib

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "LeonidaLoader_v0.7.1.elf")
SRC_SHA256 = "c9742632003c7fa05a2c5fd17c2bd7265b35b3653144b91c15c639babd41abbc"

# Official 0.7.1 loader only accepts firmware 0x13600000 / 13.60 offsets in its startup
# (11 bytes, 6 hunks, file offsets 0x630b..0x635e). Make it run on FW 14.23 before the
# per-launch rebase. Applying these to the unmodified official ELF gives exactly the
# file hardware-tested as LeonidaLoader_v0.7.1_1423.elf.
FW1423_HUNKS = [
    (0x630b, bytes.fromhex("6013"), bytes.fromhex("2314")),
    (0x631b, bytes.fromhex("34"), bytes.fromhex("32")),
    (0x632a, bytes.fromhex("809e8c"), bytes.fromhex("a09e8d")),
    (0x633c, bytes.fromhex("c0d9"), bytes.fromhex("40da")),
    (0x634e, bytes.fromhex("14"), bytes.fromhex("15")),
    (0x635c, bytes.fromhex("288209"), bytes.fromhex("78880a")),
]


# ---------------- rebase plan (replayed on the console by the PS5 payload) ----------------
# build(..., record=True) records every edit it makes as a small op list ("plan"). The on-console
# daemon (ps5-payload/leonida1423d) replays the plan on the official ELF with the slide read from
# ps5debug at each GTA VI launch - no capstone / Python needed on the console. gen_plan_data.py
# turns the plan into the C header embedded in the payload.
PLAN_MAGIC = b"L1423PL1"
PLAN_ABS = 0     # set bytes:   u32 off, u32 len, bytes[len]
PLAN_ADD32 = 1   # u32 at off = base + slide
PLAN_ADD64 = 2   # u64 at off = base + slide
PLAN_SUB32 = 3   # u32 at off = base - slide (base is the slide-0 value, e.g. -v & 0xffffffff)
PLAN_SEAL = 4    # menu seal: u32 digest_fo, u32 hash_fo, u32 hash_len, u32 blob_fo, u32 salt, u32 plain_len, bytes plain
PLAN_SEAL_SALT = 0x4c5a4b31


class Plan:
    """Edit log of build(): replay it on the official ELF with any slide."""

    def __init__(self):
        self.ops = []

    def abs(self, off, data):
        self.ops.append((PLAN_ABS, off, bytes(data)))

    def add32(self, off, base):
        self.ops.append((PLAN_ADD32, off, base & 0xFFFFFFFF))

    def add64(self, off, base):
        self.ops.append((PLAN_ADD64, off, base & 0xFFFFFFFFFFFFFFFF))

    def sub32(self, off, base):
        self.ops.append((PLAN_SUB32, off, base & 0xFFFFFFFF))

    def seal(self, digest_fo, hash_fo, hash_len, blob_fo, plain):
        self.ops.append((PLAN_SEAL, digest_fo, hash_fo, hash_len, blob_fo, PLAN_SEAL_SALT, bytes(plain)))

    def encode(self):
        out = bytearray(PLAN_MAGIC)
        out += struct.pack("<I", len(self.ops))
        for op in self.ops:
            k = op[0]
            if k == PLAN_ABS:
                out += struct.pack("<BII", k, op[1], len(op[2])) + op[2]
            elif k in (PLAN_ADD32, PLAN_SUB32):
                out += struct.pack("<BII", k, op[1], op[2])
            elif k == PLAN_ADD64:
                out += struct.pack("<BIQ", k, op[1], op[2])
            elif k == PLAN_SEAL:
                out += struct.pack("<BIIIIII", k, op[1], op[2], op[3], op[4], op[5], len(op[6])) + op[6]
            else:
                raise AssertionError(k)
        out += hashlib.sha256(bytes(out)).digest()  # footer: sha256 of everything above
        return bytes(out)


def _apply_fw1423(d, plan=None):
    """Turn the official 0.7.1 loader into the 14.23 base build (in place)."""
    for off, old, new in FW1423_HUNKS:
        cur = bytes(d[off:off + len(old)])
        if cur != old:
            raise AssertionError(("loader firmware patch mismatch", hex(off), cur.hex(), old.hex()))
        d[off:off + len(new)] = new
        if plan is not None:
            plan.abs(off, new)


def _load_src():
    raw = open(SRC, "rb").read()
    h = hashlib.sha256(raw).hexdigest()
    if h != SRC_SHA256:
        raise SystemExit("LeonidaLoader_v0.7.1.elf: sha256 %s != expected %s (need the official v0.7.1 loader)" % (h, SRC_SHA256))
    return bytearray(raw)

ANCHORS=[0xa7eaa00,0xb3ad5f0,0xe0dbcb0,0x9367890,0x401050,0xebc7e80,0xa7ea780,0xa6caff0,0xa7df5a0,0x707c1fb,0xe7be220,0xe086f00,0xebc7e98,0xeb6f4d0,0x153c28c,0x9369717,0xc7757fc,0xb3a9500,0xb3b1b18,0xc775800,0xe465fc8,0x936be10,0xebbbb08,0x1b53b30,0x90f0c10,0x707c200,
         # menu code-hook caves + patch sites (code immediates + data table 0x9a0e90) - missed in the first rebase
         0x936b800,0x1337550,0x936b860,0x133e44b,0x936b890,0x15680d0,0x936b8e0,0x9514d1,0x936ba40,0x1a33dc9,
         0x936ba80,0x5de7c72,0x936bb00,0x707df70,0x936bb30,0x1991470,0x936bb60,0x71604f0,0x936bc40,0x6ed3f1a,
         0x936bc90,0x6ed695a,0x936b9f0,0x820230,0x936b9a0,0x30487f0,0x936bce0,0x6ea5002,0x936b600,0x85facc1,
         # 60 FPS patch sites (data table 0x9a11d0) + other code-patch targets in the loader .text
         0x4373e51,0x44d2be1,0x4373ef3,0x45ec831,0x48a326e,0x48a3288,0x891c81e,0x891c838,0x892228c,0x89222a7]
HOOK_REC_FILE=0x9a0e90   # 13 records x 0x40: +0x08 cave VA, +0x20 patch-site VA
FPS_TAB_FILE=0x9a11d0    # 4 records x 0x20: +0x00 site VA
# rodata signature table used by the game-detection loop (VA 0x99d3e0, 6 rows x 24 bytes: {u64 addr, u32 size, u32 pad, u64 0})
TABLE_6_VA=0x99d3e0
TABLE_6_ORIG=[0x401050,0x707c1d0,0xa6cafe8,0xa6caff8,0xa7df598,0xa7df5a8]
def build(slide, bypass_filter=True, out=None, bypass_fingerprint=False, skip_anchor_loop=True, record=False):
    d=_load_src()
    plan = Plan() if record else None
    _apply_fw1423(d, plan)
    counts={}
    for i,orig in enumerate(TABLE_6_ORIG):
        fo=TABLE_6_VA+0x4000+i*24
        assert struct.unpack_from("<Q",d,fo)[0]==orig, (hex(fo), hex(orig))
        struct.pack_into("<Q",d,fo,(orig+slide)&0xFFFFFFFFFFFFFFFF)
        if plan is not None: plan.add64(fo, orig)
    for v in ANCHORS:
        pat=struct.pack("<I",v); pos=0; n=0
        while True:
            i=d.find(pat,pos,0x8efb90)
            if i<0: break
            d[i:i+4]=struct.pack("<I",(v+slide)&0xFFFFFFFF); pos=i+4; n+=1
            if plan is not None: plan.add32(i, v)
        counts[v]=n
    # data tables holding 13.60 game addresses: slide them too (menu code-hook records + 60 FPS sites)
    for i in range(13):
        o = HOOK_REC_FILE + i * 0x40
        for off in (0x08, 0x20):
            v = struct.unpack_from("<Q", d, o + off)[0]
            if 0x400000 <= v < 0xebc8000:
                struct.pack_into("<Q", d, o + off, (v + slide) & 0xFFFFFFFFFFFFFFFF)
                if plan is not None: plan.add64(o + off, v)
    for i in range(4):
        o = FPS_TAB_FILE + i * 0x20
        v = struct.unpack_from("<Q", d, o)[0]
        if 0x400000 <= v < 0xebc8000:
            struct.pack_into("<Q", d, o, (v + slide) & 0xFFFFFFFFFFFFFFFF)
            if plan is not None: plan.add64(o, v)
    # 0xf5ce: mov ecx, 0x401043 - trampoline jmp target constant (0x401050-0xd) also needs the slide
    assert d[0x135ce]==0xb9 and struct.unpack_from("<I",d,0x135cf)[0]==0x401043, (hex(d[0x135ce]), d[0x135cf:0x135d3].hex())
    struct.pack_into("<I",d,0x135cf,(0x401043+slide)&0xFFFFFFFF)
    if plan is not None: plan.add32(0x135cf, 0x401043)
    assert d[0x10f46:0x10f4a]==struct.pack("<I",0xf0000000), d[0x10f46:0x10f4a].hex()
    d[0x10f46:0x10f4a]=struct.pack("<I",(-(0x10000000+slide))&0xFFFFFFFF)
    if plan is not None: plan.sub32(0x10f46, 0xf0000000)

    # 0x156c0 code-patch helper has un-slid image bounds (0x401000 .. 0x936c000):
    # on 14.23 (base 0x3e0bc000) every game address is above 0x936c000 -> 'script hook write failed'
    assert struct.unpack_from("<I", d, 0x156ee + 0x4000)[0] == 0x401000, hex(struct.unpack_from("<I", d, 0x156ee + 0x4000)[0])
    assert struct.unpack_from("<I", d, 0x156fd + 0x4000)[0] == 0x936c000, hex(struct.unpack_from("<I", d, 0x156fd + 0x4000)[0])
    struct.pack_into("<I", d, 0x156ee + 0x4000, (0x401000 + slide) & 0xFFFFFFFF)
    struct.pack_into("<I", d, 0x156fd + 0x4000, (0x936c000 + slide) & 0xFFFFFFFF)
    if plan is not None:
        plan.add32(0x156ee + 0x4000, 0x401000)
        plan.add32(0x156fd + 0x4000, 0x936c000)
    if bypass_filter:
        # 0x15d13 test rax,rax (48 85 c0); 0x15d16 je 0x15e10 (0f 84 f4 00 00 00)
        assert d[0x15d13:0x15d1c]==bytes.fromhex("4885c00f84f4000000"), d[0x15d13:0x15d1c].hex()
        d[0x15d16:0x15d1c]=b"\x90"*6
        if plan is not None: plan.abs(0x15d16, b"\x90"*6)
    if bypass_fingerprint:
        # 0xcca3 test ecx,ecx (85 c9); 0xcca5 jne 0xcae0 (0f 85 35 fe ff ff) -> jmp 0xcae0
        assert d[0x10ca3:0x10cab]==bytes.fromhex("85c90f8535feffff"), d[0x10ca3:0x10cab].hex()
        d[0x10ca3:0x10cab]=bytes.fromhex("e938000000909090")
        if plan is not None: plan.abs(0x10ca3, bytes.fromhex("e938000000909090"))
    if skip_anchor_loop:
        # 0xcaf7 lea r13,[r12+r12*2] (4f 8d 2c 64); ... -> jmp 0xcdc9 (skip the 6-region fingerprint loop)
        assert d[0x10af7:0x10aff]==bytes.fromhex("4f8d2c64488d05de"), d[0x10af7:0x10aff].hex()
        d[0x10af7:0x10aff]=bytes.fromhex("e9cd020000909090")
        if plan is not None: plan.abs(0x10af7, bytes.fromhex("e9cd020000909090"))
    # E-31 self-integrity gate (VA 0xe18e, file 0x1218e): the loader SHA-256s the embedded menu ELF
    # (file 0xa6b160..0xc03328) and requires it to match a signed digest (constant 0xa514d0 + .leonida_tag).
    # Our menu rebase changes those bytes, so bypass it: test eax,eax ; je 0xe1b6  ->  jmp 0xe1b6
    assert d[0x1218e:0x12192] == bytes.fromhex("85c07424"), d[0x1218e:0x12192].hex()
    d[0x12190] = 0xEB
    if plan is not None: plan.abs(0x12190, b"\xeb")
    MENU_INFO = _menu_rebase(d, slide, plan)
    MENU_INFO.update(_menu_data_rebase(d, slide, plan))
    MENU_INFO.update(_menu_resolver_slide(d, slide, plan))
    MENU_INFO.update(_menu_seal_fix(d, plan))
    MENU_INFO.update(_menu_testflag_fix(d, plan))
    counts["menu"] = MENU_INFO
    counts["vipatch"] = _vi_patch_rebase(d, slide, plan)
    data=bytes(d)
    if out: open(out,"wb").write(data)
    if record: counts["plan"] = plan.encode()
    return data, counts

# --- VI-Patches (menu Misc -> VI-Patches): the loader carries 22 patch descriptors in its own
# .data.rel.ro table (VA 0x99d510, 0x30 bytes each: name ptr, count, pad, records ptr). Every record is
# 0x20 bytes: {u64 game address, u32 size, pad, u64 a, u64 b}. The game addresses are 13.60-layout
# (e.g. skip intro logos 0x4877f43 / 0x4877f50, no clothing 0x9369580..., close game fix 0x69743b2,
# weather fix 0x18e7406). They never got +slide, so the loader's code-patch helper 0x156c0 (whose valid
# range we already slid to 0x401000+slide..0x936c000+slide) refused every write -> "VI-Patches saved
# patch X: write FAILED" and none of the VI-Patches did anything on 14.23. Slide the target address of
# every game-address record here. (2026-12-25 16:1x, user toggled Skip intro logos + No clothing.)
VI_PATCH_TBL_VA = 0x99d510
VI_PATCH_N = 22
VI_PATCH_ENTRY = 0x30
VI_PATCH_REC = 0x20
VI_PATCH_TOTAL_GAME_RECORDS = 129
LOADER_VA_TO_FILE = 0x4000   # loader sections: file offset = VA + 0x4000


def _loader_relocs(d):
    """R_X86_64_RELATIVE relocations (r_offset -> addend) of the official loader ELF."""
    e_shoff = struct.unpack_from("<Q", d, 0x28)[0]
    e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<HHH", d, 0x3A)
    shs = [struct.unpack_from("<IIQQQQIIQQ", d, e_shoff + i * e_shentsize) for i in range(e_shnum)]
    shstr_off = shs[e_shstrndx][4]

    def nm(off):
        a = shstr_off + off
        return d[a:a + d[a:].index(0)].decode("latin1")

    rel = {}
    for s in shs:
        if nm(s[0]) == ".rela.dyn":
            for i in range(0, s[5], 24):
                r_off, r_info, r_add = struct.unpack_from("<QQq", d, s[4] + i)
                if (r_info & 0xFFFFFFFF) == 8:
                    rel[r_off] = r_add
    return rel


def vi_patch_groups(src_d=None):
    """Return the 22 VI-Patch groups as [index] -> list of (game_va, new_bytes, old_bytes).
    new_bytes = the 0x18-field blob (p2, written to the game), old_bytes = the 0x10-field blob (p1).
    Addresses are 13.60-layout: add the launch slide before writing to the game."""
    d = bytes(src_d) if src_d is not None else _load_src()
    rel = _loader_relocs(d)
    groups = []
    for i in range(VI_PATCH_N):
        ent = VI_PATCH_TBL_VA + i * VI_PATCH_ENTRY
        cnt = struct.unpack_from("<I", d, ent + 8 + LOADER_VA_TO_FILE)[0]
        recs = rel.get(ent + 0x10)
        g = []
        for j in range(cnt):
            fo = recs + j * VI_PATCH_REC + LOADER_VA_TO_FILE
            addr, sz = struct.unpack_from("<QI", d, fo)
            p1 = rel.get(recs + j * VI_PATCH_REC + 0x10, 0)
            p2 = rel.get(recs + j * VI_PATCH_REC + 0x18, 0)
            old = d[p1 + LOADER_VA_TO_FILE:p1 + LOADER_VA_TO_FILE + sz] if p1 else None
            new = d[p2 + LOADER_VA_TO_FILE:p2 + LOADER_VA_TO_FILE + sz] if p2 else None
            g.append((addr, new, old))
        groups.append(g)
    return groups


def vi_patch_rebase_count(slide):
    d = _load_src()
    counts = _vi_patch_rebase(d, slide)
    return counts


def _vi_patch_rebase(d, slide, plan=None):
    rel = _loader_relocs(d)
    n = 0
    for i in range(VI_PATCH_N):
        ent = VI_PATCH_TBL_VA + i * VI_PATCH_ENTRY
        cnt = struct.unpack_from("<I", d, ent + 8 + LOADER_VA_TO_FILE)[0]
        recs = rel.get(ent + 0x10)
        if not recs or cnt == 0:
            raise AssertionError(("vi-patch descriptor", i, hex(ent), cnt, recs))
        for j in range(cnt):
            fo = recs + j * VI_PATCH_REC + LOADER_VA_TO_FILE
            addr, sz = struct.unpack_from("<QI", d, fo)
            if 0x400000 <= addr <= 0x936c000:
                if addr + sz > 0x936c000:
                    raise AssertionError(("vi-patch record out of image", hex(addr), hex(sz)))
                struct.pack_into("<Q", d, fo, (addr + slide) & 0xFFFFFFFFFFFFFFFF)
                if plan is not None: plan.add64(fo, addr)
                n += 1
    if n != VI_PATCH_TOTAL_GAME_RECORDS:
        raise AssertionError(("vi-patch game record count", n))
    return {"vi_patch_addrs": n}


# ---------------- embedded menu ELF rebase (14.23 ASLR game base) ----------------
# The loader carries the Leonida Menu as an embedded ELF (file offset 0xa6b160, code VA 0 == off+0x1000).
# Its game addresses were linked for a game image at 0x400000. On 14.23 the game image base is random
# (base = 0x400000 + slide): every absolute game address in the menu .text needs +slide, and the call
# wrapper at 0x88acd (id + 0x400000 -> game address) needs 0x400000 replaced by the real game base.
MENU_OFF = 0xa6b160
MENU_TEXT_OFF = MENU_OFF + 0x1000
MENU_TEXT_SIZE = 0x10ec1d
MENU_WRAPPER = 0x88acd
MENU_WRAPPER_BASE_SITE = 0x88b36
MENU_RESOLVER = 0x89179   # second id-resolver: [rdi ^ key] table lookup (crash rip 0x920048918d)
MENU_MAX_IMG = 0xebc8000  # upper bound of the 13.60 game image (checked by menu code); above = constants
# Instructions whose immediate is a non-address constant (32-bit hash, range/handle/timer bound,
# struct flag, packed UI header, or fixed-point math constant) that happens to fall in 0x400000..0xebc8000.
MENU_HASH_KEEP = {
    0xd8c28,   # mov qword [rbp-0xa0], 0x19286a9 - camera script hash passed to 0x6b1bc70
    # Pointer/handle/timer/cap bounds (sliding widens safety checks by +slide or breaks timers):
    0x376a,    # cmp rax, 0xa7d8c0       (range width after sub)
    0x27454,   # cmp rax, 0x1623fff      (vtable range width after lea rax,[rdx-0x936c000])
    0x2ce51,   # cmp eax, 0xfffffd       (handle upper bound in main tick)
    0x3c861,   # cmp r10, 0x4c4b40       (5s microsecond timer: 5,000,000 us)
    0x3c954,   # cmp rdi, 0x3938700      (60s microsecond timer: 60,000,000 us)
    0x3ca54,   # cmp rdi, 0x17d7840      (25s microsecond timer: 25,000,000 us)
    0x43945,   # cmp rcx, 0x989298       (9,999,000 decimal cap)
    0xabc59,   # cmp edx, 0xfffffd       (handle upper bound)
    0xac13d,   # cmp rdi, 0xe4e1bf       (range width: 14,999,999)
    0xb796d,   # cmp ecx, 0xfffffe       (handle upper bound)
    0xe9192,   # cmp rcx, 0x7ffffff      (range width)
    0xed2a8,   # cmp rcx, 0x8f6bfff      (.text size width after lea rcx,[rax-0x400000])
    # Struct flags, slot tags, probe masks, packed UI headers, fixed-point / float bit math:
    0x5b911,   # mov dword [rax+0xec], 0x7ffffff
    0x6f9c0,   # cmp edi, 0x1000001
    0x6f9d7,   # mov dword [rbp-0x2a0], 0x1000001
    0x7ca26,   # mov dword [r13], 0x1ffffff
    0x7d121,   # mov dword [rsp+0x10], 0x1ffffff
    0x10493c,  # push 0x1ffffff
    0xddaf5, 0xde799, 0xde7c9, 0xe1a51,  # mov qword [rbx], 0x2000003 (UI packed header)
    0xdea16,   # mov qword [rbx], 0x480004 (UI packed header)
    0x75947, 0x75959, 0x759be, 0x759d0,  # fixed-point math constants (0x443880, 0x3ed60b0, 0x3ffc968, 0x3ff7793)
    0xb79ad,   # add eax, 0x7f8000       (float exponent bit math)
    # 32-bit JOAAT hashes, split hash addends, 3-char tags, RGB compare:
    0x2e73, 0x3375,    # 0x7b8beaf
    0x14aa9,           # lea r14, [rax+0xa043c43] (0xbf800000 + 0xa043c43 = 0xc9843c43)
    0x2dda2,           # cmp ecx, 0x535732 ("2WS")
    0x350e0, 0x9d0ce,  # 0x904117
    0x52867,           # 0xf2bfe2
    0x58d99,           # add rax, 0x88925a9 (0x90838a13 + 0x88925a9 = 0x990cafbc)
    0x704ec,           # 0x7cbec0f
    0x7d790,           # 0x794c279
    0x88a74,           # 0x8bd758c
    0xc0b9f, 0xc0ba7, 0xc0c54,  # 0x83e46a4, 0xc6e5db4, 0x19332a3
    0xc93cd,           # 0xdca6e6
    0xce64e,           # 0xc5b4035
    0xe19c2,           # 0x10bda73
    0xe21f3, 0xe220b, 0xe2337,  # 0x6c0ba6f, 0xd109c91, 0xc8d8754 (hash switch)
    0xfd8b7,           # cmp eax, 0xededf0 (RGB #ededf0 after and eax, 0xffffff)
}
MENU_CONSTS = {
    0xffffff, 0xfffffff, 0x1000193, 0x4000080, 0x4000081, 0xbed83b, 0xfff000, 0x1fffff0,
    0x420000, 0x460000, 0x490000, 0x4a0000, 0x4b0000, 0x4f0000, 0x510000, 0x520000, 0x540000,
    0xff0000, 0x7fe0000, 0x1000000, 0x2480000, 0x500000, 0x4000000, 0x8000000, 0xfc00001,
    # 32-bit JOAAT hashes appearing at multiple sites (including Jason's model hash 0x072b3ff4):
    0x072b3ff4, 0x0b98d9aa, 0x01c46ad2, 0x08171d92, 0x066532dd, 0x02874ce7,
    0x05a6c39d, 0x0334bb5e, 0x00df3c93, 0x0985827f,
    # UI / HUD RGB color literals (24-bit 0xRRGGBB):
    0x5492ad, 0x5a3a1a, 0x5ccb4a, 0x5ce07a, 0x5f6368, 0x6a4408, 0x6cff7a, 0x6ee7a0,
    0x70a8ff, 0x7cc4ff, 0x7d7d7d, 0x7fd0d0, 0x80868b, 0x888888, 0x8a0b18, 0x8a4512,
    0x8a5a0a, 0x8a8a8a, 0x969696, 0x97c07b, 0x9e0f1e, 0xa01020, 0xacadb4, 0xb4b4b4,
    0xb4bec8, 0xb4c8ff, 0xb5651d, 0xc8142a, 0xc88a00, 0xc9d6ea, 0xcfe8e8, 0xd02828,
    0xd7853a, 0xd81e30, 0xd8303a, 0xd9a21b, 0xdadce0, 0xe0203a, 0xe080ff, 0xe2b53e,
    0xe37fa8, 0xe4e4e4, 0xe8323f, 0xeef4ff, 0xf08a1c, 0xf1f3f4, 0xf4c542, 0xf4f8ff,
    0xf5f5f5, 0xf9f9f9, 0xff00ff, 0xff4b4b, 0xff5050, 0xff5a50, 0xff6ec7, 0xffa040,
    0xffa51f, 0xffc83c, 0xffd23c, 0xffe070, 0xffe08a, 0xffe9a0, 0xfff3b0, 0xfff6d0,
    0xfff8f0,
}

# Helpers that accept a native handler ID in a non-rdi argument register and forward it to 0x88acd thunks:
#   0xb56f6(obj, id, ...) -> 0x89240
#   0xbd9fc(arg, id)      -> 0x9650d -> 0x8927b -> 0x89240
#   0xc12a1(a, b, c, id, ...) -> 0xc1274 -> 0x89240
MENU_ID_ARG_HELPERS = {
    0xb56f6: ("rsi", "esi"),
    0xbd9fc: ("rsi", "esi"),
    0xc12a1: ("rcx", "ecx"),
}

_REG_FAMILIES = {
    "rax": ("rax", "eax"), "eax": ("rax", "eax"),
    "rcx": ("rcx", "ecx"), "ecx": ("rcx", "ecx"),
    "rdx": ("rdx", "edx"), "edx": ("rdx", "edx"),
    "rbx": ("rbx", "ebx"), "ebx": ("rbx", "ebx"),
    "rsi": ("rsi", "esi"), "esi": ("rsi", "esi"),
    "rdi": ("rdi", "edi"), "edi": ("rdi", "edi"),
}


def _wrapper_id_insns(insns):
    """mov/lea instructions whose value is passed as an un-slid offset/id to the 0x88acd wrapper
    or 0x89179 resolver (directly, through thunks, through cmov* selection, or via non-rdi helper args).
    The wrapper and resolver add the runtime base/slide themselves, so sliding these IDs double-adds
    the slide and causes an immediate SIGSEGV when the branch executes."""
    from capstone.x86_const import X86_OP_IMM, X86_OP_REG, X86_OP_MEM
    addr2idx = {ins.address: k for k, ins in enumerate(insns)}
    callers = {}
    for ins in insns:
        if ins.mnemonic in ("call", "jmp") and ins.operands and ins.operands[0].type == X86_OP_IMM:
            callers.setdefault(ins.operands[0].imm, []).append(ins.address)
    thunks = {MENU_WRAPPER, MENU_RESOLVER}
    changed = True
    while changed:
        changed = False
        for tgt in list(callers):
            if tgt in thunks or tgt not in addr2idx:
                continue
            idx = addr2idx[tgt]
            # Scan up to 80 insns so larger thunks like 0xd54d6 (-> 0x89247) are included.
            blk = insns[idx:idx + 80]
            for j in blk:
                if j.mnemonic in ("call", "jmp") and j.operands and j.operands[0].type == X86_OP_IMM and j.operands[0].imm in thunks:
                    ok = True
                    for k in blk:
                        if k.address >= j.address:
                            break
                        if k.mnemonic == "ret":
                            break
                        if k.operands and k.operands[0].type == X86_OP_REG and k.reg_name(k.operands[0].reg) in ("rdi", "edi") and (k.mnemonic.startswith("mov") or k.mnemonic in ("xor", "lea")):
                            ok = False
                    if ok:
                        thunks.add(tgt); changed = True
                    break
                if j.mnemonic == "ret":
                    break
    ids = set()

    def trace_reg_back(call_idx, init_regs):
        # Track the set of candidate registers that may hold the ID (handles cmov* chains like
        # mov eax, id1; mov ecx, id2; cmove rcx, rax; mov edi, id3; cmovne rdi, rcx; call 0x88acd).
        wanted = set(init_regs)
        for k in range(call_idx - 1, max(0, call_idx - 60), -1):
            if not wanted:
                break
            i = insns[k]
            if i.mnemonic in ("ret", "jmp") or i.mnemonic.startswith("call"):
                break
            if not i.operands or i.operands[0].type != X86_OP_REG:
                continue
            dst = i.reg_name(i.operands[0].reg)
            if dst not in wanted:
                continue
            fam = _REG_FAMILIES.get(dst, (dst,))
            if i.mnemonic.startswith("cmov") and len(i.operands) > 1 and i.operands[1].type == X86_OP_REG:
                # cmov conditionally overwrites dst with src: keep tracking dst AND start tracking src.
                src = i.reg_name(i.operands[1].reg)
                wanted.update(_REG_FAMILIES.get(src, (src,)))
            elif i.mnemonic == "mov" and len(i.operands) > 1 and i.operands[1].type == X86_OP_IMM:
                ids.add(i.address)
                wanted.difference_update(fam)
            elif i.mnemonic == "lea" and len(i.operands) > 1 and i.operands[1].type == X86_OP_MEM:
                disp = i.operands[1].mem.disp & 0xFFFFFFFF
                if 0x400000 <= disp < MENU_MAX_IMG:
                    ids.add(i.address)
                wanted.difference_update(fam)
            elif i.mnemonic == "mov" and len(i.operands) > 1 and i.operands[1].type == X86_OP_REG:
                src = i.reg_name(i.operands[1].reg)
                wanted.difference_update(fam)
                wanted.update(_REG_FAMILIES.get(src, (src,)))
            else:
                wanted.difference_update(fam)

    for t in thunks:
        for a in callers.get(t, []):
            trace_reg_back(addr2idx[a], ("rdi", "edi"))
    for h, regs in MENU_ID_ARG_HELPERS.items():
        for a in callers.get(h, []):
            trace_reg_back(addr2idx[a], regs)
    return ids


def _bt_mask_insns(insns):
    """mov reg, imm32 instructions whose immediate is a switch bitmask consumed by `bt reg, ...`."""
    from capstone.x86_const import X86_OP_IMM, X86_OP_REG
    masks = set()
    for idx, ins in enumerate(insns):
        if ins.mnemonic != "bt" or not ins.operands or ins.operands[0].type != X86_OP_REG:
            continue
        reg = ins.reg_name(ins.operands[0].reg)
        fam = _REG_FAMILIES.get(reg, (reg,))
        for k in range(idx - 1, max(0, idx - 8), -1):
            p = insns[k]
            if p.mnemonic in ("ret", "jmp") or p.mnemonic.startswith("call"):
                break
            if p.operands and p.operands[0].type == X86_OP_REG and p.reg_name(p.operands[0].reg) in fam:
                if p.mnemonic == "mov" and len(p.operands) > 1 and p.operands[1].type == X86_OP_IMM:
                    masks.add(p.address)
                break
    return masks


def _menu_rebase(d, slide, plan=None):
    from capstone import Cs, CS_ARCH_X86, CS_MODE_64
    from capstone.x86_const import X86_OP_IMM, X86_OP_MEM, X86_OP_REG, X86_REG_RIP
    code = bytes(d[MENU_TEXT_OFF:MENU_TEXT_OFF + MENU_TEXT_SIZE])
    md = Cs(CS_ARCH_X86, CS_MODE_64); md.detail = True
    insns = list(md.disasm(code, 0))
    # instruction addresses of every mov/lea <id> that feeds the 0x88acd wrapper or 0x89179 resolver
    # (directly, via thunks, cmov*, or non-rdi helper args): they must NOT get +slide.
    id_insns = _wrapper_id_insns(insns)
    bt_masks = _bt_mask_insns(insns)
    patched = 0
    for ins in insns:
        if ins.address in MENU_HASH_KEEP or ins.address in id_insns or ins.address in bt_masks:
            continue
        for op in ins.operands:
            neg = False
            if op.type == X86_OP_IMM:
                v = op.imm & 0xFFFFFFFFFFFFFFFF
                if not (0x400000 <= v < 0x10000000):
                    continue
                foff = MENU_TEXT_OFF + ins.address + ins.imm_offset
                sz = ins.imm_size
            elif op.type == X86_OP_MEM and op.mem.base != X86_REG_RIP:
                # negative disp32 = old-layout bound subtracted from a pointer, e.g. the menu camera
                # check "lea rax,[rdx - 0x936c000]; cmp rax, 0x1623fff" (0x400000+0x8f6c000, the end of
                # the 13.60 image segment). Slide the magnitude; the cmp width stays. 2026-12-25.
                neg = op.mem.disp < 0
                v = ((-op.mem.disp) if neg else op.mem.disp) & 0xFFFFFFFFFFFFFFFF
                if not (0x400000 <= v < 0x10000000):
                    continue
                foff = MENU_TEXT_OFF + ins.address + ins.disp_offset
                sz = ins.disp_size
                if sz == 2 and v >= 0x10000:
                    sz = 4  # capstone reports the operand size (2) for 66-prefixed cmp word [abs32], imm8
            else:
                continue
            if v in MENU_CONSTS or v > MENU_MAX_IMG:
                continue
            if sz != 4:
                raise AssertionError((hex(ins.address), ins.mnemonic, ins.op_str, sz))
            cur = struct.unpack_from("<I", d, foff)[0]
            if neg:
                if cur != ((-v) & 0xFFFFFFFF):
                    raise AssertionError((hex(foff), hex(cur), hex(-v)))
                if v + slide >= 0x80000000:
                    raise AssertionError(("neg disp slide overflow", hex(v), hex(slide)))
                struct.pack_into("<I", d, foff, (-(v + slide)) & 0xFFFFFFFF)
                if plan is not None: plan.sub32(foff, (-v) & 0xFFFFFFFF)   # base = the slide-0 value
            else:
                if cur != (v & 0xFFFFFFFF):
                    raise AssertionError((hex(foff), hex(cur), hex(v)))
                struct.pack_into("<I", d, foff, (v + slide) & 0xFFFFFFFF)
                if plan is not None: plan.add32(foff, v)
            patched += 1
    base = (0x400000 + slide) & 0xFFFFFFFF
    cur = struct.unpack_from("<I", d, MENU_TEXT_OFF + MENU_WRAPPER_BASE_SITE + 2)[0]
    if cur != base:
        raise AssertionError(("wrapper base not slid to base", hex(cur), hex(base)))
    return {"menu_patches": patched, "menu_ids": len(id_insns)}

# --- menu static-data game pointers (not code): the 00:33 crash was menu 0xa5d7 dereferencing
# table 0x165970 -> 0xdb96d10 (a 13.60 address that never got +slide). These tables live in the
# menu's .data.rel.ro / .rodata; the hash/id constants that share the same numeric range must NOT be slid.
# Note: tables 0x12eea0..0x12eeb8 (indexed at 0x67798) and 0x168cf0..0x168d00 (indexed at 0x67945)
# hold 0x88acd native wrapper IDs (called via thunk 0x89dc1 -> 0x89240 -> 0x88acd), NOT direct
# addresses, so they must stay un-slid to avoid double-adding the slide.
MENU_DATA_QWORDS = {
    0x165970: 0xdb96d10, 0x165978: 0xdb96d14, 0x165980: 0xdb96d4c,   # read at 0xa5c2 (crash site)
    0x166290: 0xa78d3b8, 0x166298: 0xa78d418, 0x1662a0: 0xa78d4d8,   # pointer table compared at 0xc05f3
    0x12f1a0: 0xe086f00, 0x12f1a8: 0xe7be220, 0x12f1b0: 0xafab49c, 0x12f1b8: 0xafab4a0,  # table at 0x7150c
    0x15eff0: 0x41f230, 0x15eff8: 0xa2f170, 0x15f000: 0x4788d0, 0x15f008: 0x4226d0, 0x15f010: 0x4789c0,  # fn table at 0xafce4
}
MENU_DATA_DWORDS = {
    # vehicle handling field addresses (record = name ptr, dword game ptr, flags): 0x111608..0x1116e8
    0x111608: 0xa6b2630, 0x111628: 0xa6b25b0, 0x111648: 0xa6b25b0, 0x111668: 0xa6b25b0, 0x111688: 0xa6b25b0,
    0x1116a8: 0xa6b2530, 0x1116c8: 0xa6b25f0, 0x1116e8: 0xa6b25b0,
    # 12-byte records indexed at 0x5856f (5 entries)
    0x167570: 0xa6b25b0, 0x16757c: 0xa6b25b0, 0x167588: 0xa6b2530, 0x167594: 0xa6b2630, 0x1675a0: 0xa6b2570,
}


# --- resolver pre-init guard: 0x89179 does rdx = rdi ^ key (key qword at 0x199b50), rax = [rdx].
# Before menu init the key is 0, so a hook firing early (OnAcquire 0x6f23f -> 0x7617b -> ... -> 0xe4d59
# -> thunk 0xb6fb4 -> 0x89179 with id 0xe0ec6c0) read [0xe0ec6c0] -> SIGSEGV at rip 0x920048918d
# (crashes 00:56 / 01:00). Guard: key == 0 -> return 0 (callers already handle a null result).
MENU_RESOLVER_VA = 0x89179
MENU_RESOLVER_KEY = 0x199b50
MENU_RESOLVER_CAVE = 0x193d00  # unused 896-byte zero gap between .rodata (0x193c80) and .dynamic (0x194000); whole image is mapped RWX
MENU_RESOLVER_RESUME = 0x89183  # movabs rcx, 0xffff800000000000

def _menu_resolver_slide(d, slide, plan=None):
    """Resolver 0x89179 does rdx = rdi ^ key; rax = [rdx]. On the unmodified 13.60 menu the key is 0
    and rdi is a 13.60-layout address. Our 14.23 rebase slid every other id, so the resolver ids stay
    13.60-layout and the resolver must add the slide itself (same as the 0x88acd wrapper adds the base).
    The old key==0 guard is not enough: the menu's key-init routine (0x6f5e7) SHA-256s its data blob
    (0x12cec0, 0x66dc bytes) and our slid data tables inside the blob change that hash -> the key became
    a random 64-bit value per run (crashes 01:13/01:25/01:28 at rip 0x920048918d). The key is only read
    at 0x88b2b (wrapper xor) and 0x8917c (resolver xor), so bypass both: NOP the wrapper xor and make
    the resolver add the slide instead."""
    assert slide < 0x80000000
    entry = MENU_OFF + 0x1000 + MENU_RESOLVER_VA
    orig = d[entry:entry + 10]
    assert bytes(orig) == bytes.fromhex("4889fa483315cd091100"), bytes(orig).hex()
    c = MENU_RESOLVER_CAVE
    cave_fo = MENU_OFF + 0x1000 + c
    assert all(b == 0 for b in d[cave_fo:cave_fo + 64]), d[cave_fo:cave_fo + 32].hex()
    cave = bytearray()
    cave += bytes.fromhex("4889fa")                                  # mov rdx, rdi
    cave += bytes.fromhex("4881c2") + struct.pack("<i", slide)       # add rdx, slide (sign-ext imm32)
    cave += b"\xe9" + struct.pack("<i", MENU_RESOLVER_RESUME - (c + 15))  # jmp 0x89183
    assert len(cave) == 15
    d[cave_fo:cave_fo + 15] = cave
    # entry: jmp cave ; nops
    jmp = b"\xe9" + struct.pack("<i", c - (MENU_RESOLVER_VA + 5)) + b"\x90" * 5
    d[entry:entry + 10] = jmp
    # wrapper 0x88b2b: xor rax, qword ptr [rip + ...]  -> nops (key ignored)
    wz = MENU_OFF + 0x1000 + 0x88b2b
    assert d[wz:wz + 7] == bytes.fromhex("4833051e101100"), d[wz:wz + 7].hex()
    d[wz:wz + 7] = b"\x90" * 7
    if plan is not None:
        plan.abs(cave_fo, bytes(cave[:6]))        # mov rdx, rdi ; add rdx, imm32
        plan.add32(cave_fo + 6, 0)                # imm32 = slide
        plan.abs(cave_fo + 10, bytes(cave[10:15]))  # jmp back
        plan.abs(entry, jmp)
        plan.abs(wz, b"\x90" * 7)
    return {"resolver_slide": 1, "wrapper_nokey": 1}

def _menu_data_rebase(d, slide, plan=None):
    n = 0
    for va, orig in MENU_DATA_QWORDS.items():
        fo = MENU_OFF + 0x1000 + va
        cur = struct.unpack_from("<Q", d, fo)[0]
        if cur != orig:
            raise AssertionError(("menu data qword", hex(va), hex(cur), hex(orig)))
        struct.pack_into("<Q", d, fo, (orig + slide) & 0xFFFFFFFFFFFFFFFF)
        if plan is not None: plan.add64(fo, orig)
        n += 1
    for va, orig in MENU_DATA_DWORDS.items():
        fo = MENU_OFF + 0x1000 + va
        cur = struct.unpack_from("<I", d, fo)[0]
        if cur != orig:
            raise AssertionError(("menu data dword", hex(va), hex(cur), hex(orig)))
        struct.pack_into("<I", d, fo, (orig + slide) & 0xFFFFFFFF)
        if plan is not None: plan.add32(fo, orig)
        n += 1
    return {"menu_data_slots": n}


# --- SEAL self-check (the 03:14 "This copy of Leonida was modified" notice): the menu SHA-256-hashes its own
# data blob (0x12cec0, 0x66dc0) -> 32-byte key at 0x199c20, compares it with SEAL+8 (0x196ba0), then decrypts
# the 0x70-byte string table at 0x195058 with a sha256(key + u32le(block) + u32le(0x4c5a4b31)) keystream and
# requires FNV-1a == 0x87569d75. Our slid data tables change the blob hash, so: point SEAL+8 at the new digest
# and re-encrypt the string table with the new key so it still decodes to the original strings.
MENU_SEAL_OFF = 0x195050      # {u32 blob_off, u32 blob_len}
MENU_SEAL_DIGEST = 0x196ba0   # SEAL+8: expected sha256 of the blob
MENU_SEAL_BLOB = 0x195058
MENU_SEAL_FNV = 0x87569d75
MENU_SEAL_PLAIN = bytes.fromhex(
    "4d61646520427920416c65785a65726f0068747470733a2f2f676f6f646665656c696e67732e6363003c7020616c69676e3d2200223e3c666f6e7420666163653d2224666f6e7400222073697a653d22002220636f6c6f723d2200223e003c2f666f6e743e3c2f703e00000000000000")

def _menu_seal_fix(d, plan=None):
    import hashlib
    off, ln = struct.unpack_from("<II", d, MENU_TEXT_OFF + MENU_SEAL_OFF)
    digest = hashlib.sha256(bytes(d[MENU_TEXT_OFF + off:MENU_TEXT_OFF + off + ln])).digest()
    fo = MENU_TEXT_OFF + MENU_SEAL_DIGEST
    d[fo:fo + 32] = digest
    ks = b"".join(hashlib.sha256(digest + struct.pack("<II", k, 0x4c5a4b31)).digest() for k in range(4))
    assert len(MENU_SEAL_PLAIN) == 0x70
    newblob = bytes(p ^ k for p, k in zip(MENU_SEAL_PLAIN, ks))
    d[MENU_TEXT_OFF + MENU_SEAL_BLOB:MENU_TEXT_OFF + MENU_SEAL_BLOB + 0x70] = newblob
    h = 0x811c9dc5
    for x in (p ^ k for p, k in zip(newblob, ks)):
        h = ((h ^ x) * 0x1000193) & 0xFFFFFFFF
    assert h == MENU_SEAL_FNV, hex(h)
    if plan is not None:
        plan.seal(fo, MENU_TEXT_OFF + off, ln, MENU_TEXT_OFF + MENU_SEAL_BLOB, MENU_SEAL_PLAIN)
    return {"seal_digest": digest.hex()[:12], "seal_blob": 1}


# The loader's own signature verify (Ed25519-style check at 0x77480) fails on our rebased menu image, so the
# loader writes TEST block flags=6 at 0x9200000180 instead of 3. The menu then treat (flags & 3) != 3 as
# "modified" (0x88cb4) -> flag 0x196e2c=3 -> the menu force-switch to the "This copy of Leonida was modified"
# page (id 0xf3) every frame. Patch the menu's check (0x88d1b: jne 0x88d1e -> nop) so it never set the flag.
MENU_TESTFLAG_SITE = 0x88d1b

def _menu_testflag_fix(d, plan=None):
    fo = MENU_TEXT_OFF + MENU_TESTFLAG_SITE
    assert d[fo:fo + 2] == bytes([0x75, 0x01]), d[fo:fo + 2].hex()
    d[fo:fo + 2] = bytes([0x90, 0x90])
    if plan is not None: plan.abs(fo, bytes([0x90, 0x90]))
    return {"testflag_nop": 1}


if __name__=="__main__":
    slide=int(sys.argv[1],16) if len(sys.argv)>1 else 0x602dc000
    out=sys.argv[2] if len(sys.argv)>2 else "LeonidaLoader_14.23.elf"
    data,counts=build(slide, True, out)
    print("slide %#x sha256 %s counts %s" % (slide, hashlib.sha256(data).hexdigest(), counts))
