#include "plan_apply.h"
#include "sha256.h"
#include <stdio.h>
#include <string.h>

static uint32_t rd32(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static uint64_t rd64(const uint8_t *p) {
    return (uint64_t)rd32(p) | ((uint64_t)rd32(p + 4) << 32);
}

static void wr32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24);
}

static void wr64(uint8_t *p, uint64_t v) {
    wr32(p, (uint32_t)v);
    wr32(p + 4, (uint32_t)(v >> 32));
}

int leonida_plan_check(const uint8_t *plan, size_t plan_len) {
    uint8_t h[32];
    if (plan_len < 12 + 32) return -1;
    if (memcmp(plan, PLAN_MAGIC, PLAN_MAGIC_LEN) != 0) return -2;
    sha256(plan, plan_len - 32, h);
    if (memcmp(h, plan + plan_len - 32, 32) != 0) return -3;
    return 0;
}

#define FAIL(...) do { snprintf(err, errlen, __VA_ARGS__); return -1; } while (0)

int leonida_apply_plan(uint8_t *buf, size_t len, const uint8_t *plan, size_t plan_len, uint32_t slide,
                       leonida_plan_stats *st, char *err, size_t errlen) {
    size_t p = 12;
    size_t body_end = plan_len - 32;
    uint32_t nops, k;
    int rc = leonida_plan_check(plan, plan_len);
    if (rc != 0) FAIL("plan check failed (%d)", rc);
    if (st) memset(st, 0, sizeof *st);
    nops = rd32(plan + 8);
    for (k = 0; k < nops; k++) {
        uint8_t op;
        if (p >= body_end) FAIL("plan: truncated at op %u", k);
        op = plan[p++];
        switch (op) {
        case PLAN_ABS: {
            uint32_t off, ln;
            if (p + 8 > body_end) FAIL("plan: truncated ABS at op %u", k);
            off = rd32(plan + p); ln = rd32(plan + p + 4); p += 8;
            if (p + ln > body_end) FAIL("plan: ABS data overruns at op %u", k);
            if ((uint64_t)off + ln > len) FAIL("plan: ABS off %#x+%u outside image (%u)", off, ln, (unsigned)len);
            memcpy(buf + off, plan + p, ln);
            p += ln;
            if (st) st->abs_ops++;
            break;
        }
        case PLAN_ADD32: {
            uint32_t off, base;
            if (p + 8 > body_end) FAIL("plan: truncated ADD32 at op %u", k);
            off = rd32(plan + p); base = rd32(plan + p + 4); p += 8;
            if ((uint64_t)off + 4 > len) FAIL("plan: ADD32 off %#x outside image", off);
            wr32(buf + off, base + slide);
            if (st) st->add32_ops++;
            break;
        }
        case PLAN_SUB32: {
            uint32_t off, base;
            if (p + 8 > body_end) FAIL("plan: truncated SUB32 at op %u", k);
            off = rd32(plan + p); base = rd32(plan + p + 4); p += 8;
            if ((uint64_t)off + 4 > len) FAIL("plan: SUB32 off %#x outside image", off);
            wr32(buf + off, base - slide);
            if (st) st->sub32_ops++;
            break;
        }
        case PLAN_ADD64: {
            uint32_t off;
            uint64_t base;
            if (p + 12 > body_end) FAIL("plan: truncated ADD64 at op %u", k);
            off = rd32(plan + p); base = rd64(plan + p + 4); p += 12;
            if ((uint64_t)off + 8 > len) FAIL("plan: ADD64 off %#x outside image", off);
            wr64(buf + off, base + slide);
            if (st) st->add64_ops++;
            break;
        }
        case PLAN_SEAL: {
            uint32_t digest_fo, hash_fo, hash_len, blob_fo, salt, plain_len;
            uint8_t digest[32], ks[128], msg[40];
            uint32_t i, j, fnv;
            const uint8_t *plain;
            if (p + 24 > body_end) FAIL("plan: truncated SEAL at op %u", k);
            digest_fo = rd32(plan + p); hash_fo = rd32(plan + p + 4); hash_len = rd32(plan + p + 8);
            blob_fo = rd32(plan + p + 12); salt = rd32(plan + p + 16); plain_len = rd32(plan + p + 20);
            p += 24;
            plain = plan + p;
            if (p + plain_len > body_end) FAIL("plan: SEAL plain overruns");
            p += plain_len;
            if (plain_len > 128) FAIL("plan: SEAL plain too long (%u)", plain_len);
            if ((uint64_t)hash_fo + hash_len > len || (uint64_t)digest_fo + 32 > len ||
                (uint64_t)blob_fo + plain_len > len)
                FAIL("plan: SEAL range outside image");
            sha256(buf + hash_fo, hash_len, digest);
            memcpy(buf + digest_fo, digest, 32);
            memcpy(msg, digest, 32);
            for (i = 0; i < 4; i++) {
                wr32(msg + 32, i);
                wr32(msg + 36, salt);
                sha256(msg, 40, ks + 32 * i);
            }
            fnv = 0x811c9dc5u;
            for (j = 0; j < plain_len; j++) fnv = (fnv ^ plain[j]) * 0x1000193u;
            if (fnv != PLAN_SEAL_FNV) FAIL("plan: SEAL plain fingerprint %#x", fnv);
            for (j = 0; j < plain_len; j++) buf[blob_fo + j] = plain[j] ^ ks[j];
            if (st) st->seal_ops++;
            break;
        }
        default:
            FAIL("plan: unknown op %u at %u", op, k);
        }
    }
    if (p != body_end) FAIL("plan: %u trailing bytes", (unsigned)(body_end - p));
    return 0;
}
