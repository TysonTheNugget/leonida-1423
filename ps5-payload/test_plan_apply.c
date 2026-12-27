/* Host-side test for the on-console rebase engine (plan_apply.c + sha256.c). Not part of the PS5 ELF.
 *
 *   gcc -O2 -Wall -o test_plan_apply test_plan_apply.c plan_apply.c sha256.c
 *   ./test_plan_apply --selftest
 *   ./test_plan_apply <official.elf> <slide-hex> <out.elf>
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>

#include "plan_apply.h"
#include "plan_data.h"
#include "sha256.h"

static int hexeq(const uint8_t *d, const char *hex) {
    size_t n = strlen(hex) / 2;
    size_t i;
    for (i = 0; i < n; i++) {
        unsigned v;
        sscanf(hex + 2 * i, "%2x", &v);
        if (d[i] != (uint8_t)v) return 0;
    }
    return 1;
}

static int selftest(void) {
    uint8_t h[32];
    static uint8_t big[1000 * 1000];
    int rc;
    sha256("", 0, h);
    if (!hexeq(h, "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855")) return 1;
    sha256("abc", 3, h);
    if (!hexeq(h, "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad")) return 2;
    sha256("abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq", 56, h);
    if (!hexeq(h, "248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1")) return 3;
    memset(big, 'a', sizeof big);
    sha256(big, sizeof big, h);
    if (!hexeq(h, "cdc76e5c9914fb9281a1c7e284d73e67f1809a48a497200e046d39ccc7112cd0")) return 4;
    rc = leonida_plan_check(LEONIDA_PLAN, LEONIDA_PLAN_SIZE);
    if (rc != 0) { printf("plan check failed %d\n", rc); return 5; }
    /* a corrupted plan must be rejected */
    {
        static uint8_t bad[LEONIDA_PLAN_SIZE];
        memcpy(bad, LEONIDA_PLAN, sizeof bad);
        bad[100] ^= 1;
        if (leonida_plan_check(bad, sizeof bad) == 0) return 6;
    }
    printf("selftest ok\n");
    return 0;
}

int main(int argc, char **argv) {
    FILE *f;
    long sz;
    uint8_t *buf;
    uint8_t h[32];
    uint32_t slide;
    char err[256];
    leonida_plan_stats st;
    int rc;

    if (argc == 2 && strcmp(argv[1], "--selftest") == 0) return selftest();
    if (argc != 4) {
        fprintf(stderr, "usage: %s --selftest | <official.elf> <slide-hex> <out.elf>\n", argv[0]);
        return 2;
    }
    f = fopen(argv[1], "rb");
    if (!f) { perror("open"); return 2; }
    fseek(f, 0, SEEK_END);
    sz = ftell(f);
    fseek(f, 0, SEEK_SET);
    buf = (uint8_t *)malloc((size_t)sz);
    if (!buf) return 2;
    if (fread(buf, 1, (size_t)sz, f) != (size_t)sz) { fclose(f); return 2; }
    fclose(f);
    sha256(buf, (size_t)sz, h);
    if (memcmp(h, LEONIDA_SRC_SHA256, 32) != 0) { fprintf(stderr, "source sha mismatch\n"); return 3; }
    slide = (uint32_t)strtoul(argv[2], NULL, 16);
    rc = leonida_apply_plan(buf, (size_t)sz, LEONIDA_PLAN, LEONIDA_PLAN_SIZE, slide, &st, err, sizeof err);
    if (rc != 0) { fprintf(stderr, "apply failed: %s\n", err); return 4; }
    sha256(buf, (size_t)sz, h);
    printf("applied slide %#x: abs %u add32 %u add64 %u sub32 %u seal %u -> sha256 %02x%02x%02x%02x...\n",
           slide, st.abs_ops, st.add32_ops, st.add64_ops, st.sub32_ops, st.seal_ops, h[0], h[1], h[2], h[3]);
    f = fopen(argv[3], "wb");
    if (!f) { perror("out"); return 2; }
    fwrite(buf, 1, (size_t)sz, f);
    fclose(f);
    free(buf);
    return 0;
}
