/* leonida1423d.c - on-console Leonida Menu v0.7.1 rebase daemon for PS5 firmware 14.23.
 *
 * Runs on the PS5 itself: send this ELF to elfldr (:9021) or start it from Payload Manager.
 * It does what the PC tool (leonida1423.py) used to do, with no PC involved:
 *   - waits for GTA VI (eboot.bin, title PPSA38500) through ps5debug-NG (:744)
 *   - measures the game's ASLR slide (executable mapping base - 0x400000)
 *   - writes the enabled VI-Patches + the Close Game bypass right after the game starts
 *   - replays the embedded rebase plan on the official loader ELF from /data/leonida1423/
 *     LeonidaLoader_v0.7.1.elf (same edits as build_loader.py, no capstone/Python on the console)
 *   - sends the rebuilt loader to elfldr on 127.0.0.1:9021
 *   - applies the menu-open patches through ps5debug
 *
 * The GTA VI game is ASLR'd on 14.23 (new base each launch), so the loader is rebuilt for
 * every launch - that is why a fixed prebuilt ELF cannot be stored on the console.
 */
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <sys/types.h>
#include <time.h>
#include <unistd.h>

#include "plan_apply.h"
#include "plan_data.h"
#include "sha256.h"

#ifndef WORKDIR
#define WORKDIR        "/data/leonida1423"
#endif
#define SRC_PATH       WORKDIR "/LeonidaLoader_v0.7.1.elf"   /* official v0.7.1 loader (sha c9742632...) */
#define OUT_PATH       WORKDIR "/LeonidaLoader_rebased.elf" /* last rebuilt loader, for debugging */
#define LOG_PATH       WORKDIR "/daemon.log"
#define PID_PATH       WORKDIR "/daemon.pid"
#ifndef VIPATCH_CFG
#define VIPATCH_CFG    "/data/leonida/config/vipatch.cfg"
#endif
#ifndef LOADER_LOG
#define LOADER_LOG     "/data/leonida/logs/loader.log"
#endif

#ifndef PROCD_PORT
#define PROCD_PORT     744
#endif
#ifndef ELFLDR_PORT
#define ELFLDR_PORT    9021
#endif
#ifndef PM_PORT
#define PM_PORT        8084
#endif

#define PD_MAGIC       0xFFAABBCCu
#define PD_CMD_PROCLIST  0xBDAA0001u
#define PD_CMD_READMEM   0xBDAA0002u
#define PD_CMD_WRITEMEM  0xBDAA0003u
#define PD_CMD_MAPS      0xBDAA0004u
#define PD_CMD_PROCTITLE 0xBDAA000Au
#define PD_STATUS_OK     0x80000000u

#define VERSION "1.0.0"

static FILE *g_log;
static uint8_t *g_src;
static size_t g_src_len;

/* ---------------- small helpers ---------------- */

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
    wr32(p, (uint32_t)v); wr32(p + 4, (uint32_t)(v >> 32));
}

static void sleep_ms(unsigned ms) {
    usleep(ms * 1000u);
}

static void dlog(const char *fmt, ...) {
    char msg[1024];
    char line[1200];
    va_list ap;
    time_t t = time(NULL);
    struct tm tmv;
    va_start(ap, fmt);
    vsnprintf(msg, sizeof msg, fmt, ap);
    va_end(ap);
    localtime_r(&t, &tmv);
    snprintf(line, sizeof line, "[%04d-%02d-%02d %02d:%02d:%02d] %s\n",
             tmv.tm_year + 1900, tmv.tm_mon + 1, tmv.tm_mday,
             tmv.tm_hour, tmv.tm_min, tmv.tm_sec, msg);
    if (g_log) { fputs(line, g_log); fflush(g_log); }
    fputs(line, stdout);
    fflush(stdout);
}

/* ---------------- sockets ---------------- */

static int connect_local(uint16_t port, int rcv_sec, int snd_sec) {
    int s = socket(AF_INET, SOCK_STREAM, 0);
    struct sockaddr_in a;
    struct timeval tv;
    if (s < 0) return -1;
    tv.tv_sec = rcv_sec; tv.tv_usec = 0;
    setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof tv);
    tv.tv_sec = snd_sec; tv.tv_usec = 0;
    setsockopt(s, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof tv);
    memset(&a, 0, sizeof a);
    a.sin_family = AF_INET;
    a.sin_port = htons(port);
    a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (connect(s, (struct sockaddr *)&a, (socklen_t)sizeof a) != 0) { close(s); return -1; }
    return s;
}

static int recvn(int fd, void *buf, size_t n) {
    uint8_t *p = (uint8_t *)buf;
    size_t got = 0;
    while (got < n) {
        ssize_t r = recv(fd, p + got, n - got, 0);
        if (r <= 0) return -1;
        got += (size_t)r;
    }
    return 0;
}

static int sendn(int fd, const void *buf, size_t n) {
    const uint8_t *p = (const uint8_t *)buf;
    size_t sent = 0;
    while (sent < n) {
        ssize_t r = send(fd, p + sent, n - sent, 0);
        if (r <= 0) return -1;
        sent += (size_t)r;
    }
    return 0;
}

/* ---------------- ps5debug-NG protocol (port 744) ----------------
 * Request: { u32 0xFFAABBCC, u32 cmd, u32 body_len } + body
 * Reply:   8-byte head (u32 status/ignored, u32 count or length) + body
 * read/write: body = { u32 pid, u64 addr, u32 size }  (16 bytes), status 0x80000000 = ok
 */

static int pd_cmd(uint32_t cmd, const void *body, uint32_t blen, uint8_t head[8], int *out_fd) {
    int fd = connect_local(PROCD_PORT, 8, 5);
    uint8_t hdr[12];
    if (fd < 0) return -1;
    wr32(hdr, PD_MAGIC); wr32(hdr + 4, cmd); wr32(hdr + 8, blen);
    if (sendn(fd, hdr, 12) != 0 || (blen && sendn(fd, body, blen) != 0) || recvn(fd, head, 8) != 0) {
        close(fd);
        return -1;
    }
    *out_fd = fd;
    return 0;
}

typedef struct { uint32_t pid; char name[33]; } proc_info;

static int pd_proclist(proc_info *out, int max) {
    uint8_t head[8];
    int fd, i, cnt = 0;
    uint32_t num;
    uint8_t *body;
    if (pd_cmd(PD_CMD_PROCLIST, NULL, 0, head, &fd) != 0) return -1;
    num = rd32(head + 4);
    if (num == 0) { close(fd); return 0; }
    if (num > 4096) { close(fd); return -1; }
    body = (uint8_t *)malloc((size_t)num * 36);
    if (!body) { close(fd); return -1; }
    if (recvn(fd, body, (size_t)num * 36) != 0) { free(body); close(fd); return -1; }
    close(fd);
    for (i = 0; i < (int)num && cnt < max; i++) {
        out[cnt].pid = rd32(body + (size_t)i * 36 + 32);
        memcpy(out[cnt].name, body + (size_t)i * 36, 32);
        out[cnt].name[32] = 0;
        cnt++;
    }
    free(body);
    return cnt;
}

/* Returns 1 and fills title ("PPSA38500") when found, 0 when unknown, -1 on error. */
static int pd_proc_title(uint32_t pid, char title[16]) {
    uint8_t body[4], head[8];
    int fd, rc = 0;
    uint32_t n, lim, i;
    char *buf;
    wr32(body, pid);
    title[0] = 0;
    if (pd_cmd(PD_CMD_PROCTITLE, body, 4, head, &fd) != 0) return -1;
    n = rd32(head + 4);
    if (n == 0 || n >= 0x10000) { close(fd); return 0; }
    buf = (char *)malloc(n);
    if (!buf) { close(fd); return 0; }
    if (recvn(fd, buf, n) != 0) { free(buf); close(fd); return -1; }
    close(fd);
    if (n < 120) { free(buf); return 0; }
    lim = n < 184 ? n : 184;
    for (i = 0; i + 9 <= lim; i++) {
        if (!strncmp(buf + i, "PPSA", 4) || !strncmp(buf + i, "CUSA", 4)) {
            int ok = 1, k;
            for (k = 4; k < 9; k++) if (buf[i + k] < '0' || buf[i + k] > '9') { ok = 0; break; }
            if (ok) { memcpy(title, buf + i, 9); title[9] = 0; rc = 1; break; }
        }
    }
    free(buf);
    return rc;
}

static int pd_find_base(uint32_t pid, uint64_t *base_out) {
    uint8_t body[4], head[8];
    int fd, found = 0;
    uint32_t cnt, i;
    uint64_t best = 0, a;
    uint8_t *data;
    wr32(body, pid);
    if (pd_cmd(PD_CMD_MAPS, body, 4, head, &fd) != 0) return 0;
    cnt = rd32(head + 4);
    if (cnt == 0 || cnt >= 100000) { close(fd); return 0; }
    data = (uint8_t *)malloc((size_t)cnt * 58);
    if (!data) { close(fd); return 0; }
    if (recvn(fd, data, (size_t)cnt * 58) != 0) { free(data); close(fd); return 0; }
    close(fd);
    for (i = 0; i < cnt; i++) {
        const uint8_t *e = data + (size_t)i * 58;
        if (strncmp((const char *)e, "executable", 10) == 0 && e[10] == 0) {
            a = rd64(e + 0x20);
            if (!found || a < best) { best = a; found = 1; }
        }
    }
    free(data);
    if (found) *base_out = best;
    return found;
}

static int pd_readmem(uint32_t pid, uint64_t addr, void *buf, uint32_t size) {
    uint8_t body[16], st[4];
    int fd = connect_local(PROCD_PORT, 8, 5);
    if (fd < 0) return -1;
    wr32(body + 0, pid); wr64(body + 4, addr); wr32(body + 12, size);
    {
        uint8_t hdr[12];
        wr32(hdr, PD_MAGIC); wr32(hdr + 4, PD_CMD_READMEM); wr32(hdr + 8, 16);
        if (sendn(fd, hdr, 12) != 0 || sendn(fd, body, 16) != 0) { close(fd); return -1; }
    }
    if (recvn(fd, st, 4) != 0 || rd32(st) != PD_STATUS_OK) { close(fd); return -1; }
    if (recvn(fd, buf, size) != 0) { close(fd); return -1; }
    close(fd);
    return 0;
}

static int pd_writemem(uint32_t pid, uint64_t addr, const void *data, uint32_t size) {
    uint8_t body[16], st[4], hdr[12];
    int fd = connect_local(PROCD_PORT, 8, 8);
    if (fd < 0) return -1;
    wr32(hdr, PD_MAGIC); wr32(hdr + 4, PD_CMD_WRITEMEM); wr32(hdr + 8, 16);
    wr32(body + 0, pid); wr64(body + 4, addr); wr32(body + 12, size);
    if (sendn(fd, hdr, 12) != 0 || sendn(fd, body, 16) != 0) { close(fd); return -1; }
    if (recvn(fd, st, 4) != 0 || rd32(st) != PD_STATUS_OK) { close(fd); return -1; }
    if (sendn(fd, data, size) != 0) { close(fd); return -1; }
    if (recvn(fd, st, 4) != 0 || rd32(st) != PD_STATUS_OK) { close(fd); return -1; }
    close(fd);
    return 0;
}

/* ---------------- Payload Manager (:8084) ---------------- */

/* Stop a payload process through Payload Manager (POST /process_kill?pid=N).
   PM checks Origin == http://<Host header>, so send matching Host/Origin. */
static int pm_kill(uint32_t pid) {
    int fd = connect_local(PM_PORT, 5, 5);
    char req[512], buf[1024];
    int n;
    ssize_t r;
    if (fd < 0) return 0;
    n = snprintf(req, sizeof req,
                 "POST /process_kill?pid=%u HTTP/1.0\r\n"
                 "Host: 127.0.0.1:%d\r\n"
                 "Origin: http://127.0.0.1:%d\r\n"
                 "Content-Length: 0\r\n"
                 "Connection: close\r\n\r\n",
                 pid, PM_PORT, PM_PORT);
    if (sendn(fd, req, (size_t)n) != 0) { close(fd); return 0; }
    r = recv(fd, buf, sizeof buf - 1, 0);
    close(fd);
    if (r <= 0) return 0;
    buf[r] = 0;
    return strstr(buf, " 200 ") != NULL || strstr(buf, "200 OK") != NULL;
}

/* ---------------- elfldr (:9021) ---------------- */

static int send_loader(const uint8_t *data, size_t len) {
    int fd = connect_local(ELFLDR_PORT, 2, 10);
    char tmp[64];
    int rc;
    if (fd < 0) return -1;
    rc = sendn(fd, data, len);
    if (rc == 0) shutdown(fd, SHUT_WR);
    recv(fd, tmp, sizeof tmp, 0);   /* elfldr's reply is ignored (may time out) */
    close(fd);
    return rc;
}

/* ---------------- VI-Patches (written right after the game starts) ---------------- */

static uint32_t read_vipatch_mask(void) {
    char buf[64];
    int fd = open(VIPATCH_CFG, O_RDONLY);
    ssize_t n;
    if (fd < 0) return 0;
    n = read(fd, buf, sizeof buf - 1);
    close(fd);
    if (n <= 0) return 0;
    buf[n] = 0;
    return (uint32_t)strtoul(buf, NULL, 16);
}

static void apply_close_game_bypass(uint32_t pid, uint32_t slide) {
    uint64_t va = (uint64_t)LEONIDA_CLOSE_FIX_VA + slide;
    uint8_t cur[sizeof LEONIDA_CLOSE_FIX_OLD];
    if (pd_readmem(pid, va, cur, (uint32_t)sizeof cur) != 0) {
        dlog("close-game bypass: read FAILED");
        return;
    }
    if (memcmp(cur, LEONIDA_CLOSE_FIX_NEW, sizeof cur) == 0) {
        dlog("close-game bypass: already in place");
        return;
    }
    if (memcmp(cur, LEONIDA_CLOSE_FIX_OLD, sizeof cur) != 0) {
        dlog("close-game bypass: other bytes at %#llx (%02x %02x %02x %02x), not touched",
             (unsigned long long)va, cur[0], cur[1], cur[2], cur[3]);
        return;
    }
    dlog("close-game bypass @ %#llx: %s", (unsigned long long)va,
         pd_writemem(pid, va, LEONIDA_CLOSE_FIX_NEW, (uint32_t)sizeof cur) == 0 ? "applied" : "write FAILED");
}

static void apply_early_vipatches(uint32_t pid, uint32_t slide) {
    uint32_t mask = read_vipatch_mask();
    char summary[600];
    size_t spos = 0;
    int i;
    if (!mask) {
        dlog("VI-Patches: no enabled mask in %s - skipping the early write", VIPATCH_CFG);
        return;
    }
    summary[0] = 0;
    for (i = 0; i < LEONIDA_VIPATCH_N; i++) {
        uint32_t a0, a1, r;
        int ok = 0, tot = 0;
        if (!(mask & (1u << i))) continue;
        a0 = LEONIDA_VIPATCH_GROUP_START[i];
        a1 = LEONIDA_VIPATCH_GROUP_START[i + 1];
        for (r = a0; r < a1; r++) {
            const leonida_virec_t *rec = &LEONIDA_VIPATCH_TABLE[r];
            if (!rec->len) continue;
            tot++;
            if (pd_writemem(pid, (uint64_t)rec->addr + slide,
                            LEONIDA_VIPATCH_BLOB + rec->blob_off, rec->len) == 0)
                ok++;
        }
        if (spos + 32 < sizeof summary)
            spos += (size_t)snprintf(summary + spos, sizeof summary - spos, "idx %d %d/%d, ", i, ok, tot);
    }
    dlog("early VI-patches written (mask %#x): %s", mask, summary);
    if (mask & (1u << LEONIDA_CLOSE_FIX_GROUP)) apply_close_game_bypass(pid, slide);
}

/* ---------------- live menu-open patches ---------------- */

static void patch_menu_open(uint32_t pid, uint32_t slide) {
    int i;
    for (i = 0; i < 2; i++) {
        uint64_t va = (uint64_t)LEONIDA_DTOR_VAS[i] + slide;
        int ok = pd_writemem(pid, va, LEONIDA_DTOR_PATCH, (uint32_t)sizeof LEONIDA_DTOR_PATCH) == 0;
        dlog("menu-open patch @ %#llx: %s", (unsigned long long)va, ok ? "ok" : "FAILED");
    }
}

/* Log the last ~1.4 KB of the loader log (same feedback the PC tool printed). */
static void log_loader_tail(void) {
    int fd = open(LOADER_LOG, O_RDONLY);
    char buf[1536];
    off_t sz;
    ssize_t n;
    size_t start;
    char *p, *e;
    if (fd < 0) { dlog("(loader.log not readable)"); return; }
    sz = lseek(fd, 0, SEEK_END);
    if (sz <= 0) { close(fd); return; }
    start = sz > (off_t)(sizeof buf - 1) ? (size_t)(sz - (off_t)(sizeof buf - 1)) : 0;
    if (lseek(fd, (off_t)start, SEEK_SET) < 0) { close(fd); return; }
    n = read(fd, buf, sizeof buf - 1);
    close(fd);
    if (n <= 0) return;
    buf[n] = 0;
    p = strchr(buf, '\n');
    if (!p) return;
    p++;
    while (*p) {
        e = strchr(p, '\n');
        if (!e) break;
        *e = 0;
        if (*p) dlog("loader.log: %s", p);
        p = e + 1;
    }
    /* warn if the loader attached to another app (it picks the process by build bytes) */
    {
        char *t = strstr(buf, "title ");
        if (t) {
            t += 6;
            if (strncmp(t, LEONIDA_GTA_TITLE_ID, strlen(LEONIDA_GTA_TITLE_ID)) != 0) {
                char tt[12]; int k = 0;
                while (k < 9 && t[k] && t[k] != ',' && t[k] != ' ') { tt[k] = t[k]; k++; }
                tt[k] = 0;
                dlog("WARNING: the loader may have attached to another app (title %s) - close other apps before launching GTA VI", tt);
            }
        }
    }
}

/* ---------------- source loader ELF + attach ---------------- */

static int load_source(void) {
    FILE *f = fopen(SRC_PATH, "rb");
    long sz;
    uint8_t h[32];
    int i;
    if (!f) {
        dlog("FATAL: cannot open the official loader at %s", SRC_PATH);
        return -1;
    }
    fseek(f, 0, SEEK_END);
    sz = ftell(f);
    fseek(f, 0, SEEK_SET);
    if (sz < (long)LEONIDA_PLAN_SIZE || sz > (long)(64 * 1024 * 1024)) {
        dlog("FATAL: %s has an unexpected size (%ld)", SRC_PATH, sz);
        fclose(f);
        return -1;
    }
    g_src = (uint8_t *)malloc((size_t)sz);
    if (!g_src) { dlog("FATAL: out of memory (%ld bytes)", sz); fclose(f); return -1; }
    if (fread(g_src, 1, (size_t)sz, f) != (size_t)sz) { dlog("FATAL: short read of %s", SRC_PATH); fclose(f); return -1; }
    fclose(f);
    g_src_len = (size_t)sz;
    sha256(g_src, g_src_len, h);
    if (memcmp(h, LEONIDA_SRC_SHA256, 32) != 0) {
        dlog("FATAL: %s is not the official LeonidaLoader_v0.7.1.elf (sha256 %02x%02x%02x%02x... expected c9742632...)",
             SRC_PATH, h[0], h[1], h[2], h[3]);
        for (i = 0; i < 32; i++) if (h[i] != LEONIDA_SRC_SHA256[i]) break;
        return -1;
    }
    dlog("source loader ok: %s (%ld bytes, sha256 c9742632...)", SRC_PATH, sz);
    return 0;
}

static void save_rebuilt(const uint8_t *data, size_t len) {
    FILE *f = fopen(OUT_PATH, "wb");
    if (!f) return;
    fwrite(data, 1, len, f);
    fclose(f);
}

static int attach(uint32_t pid) {
    uint64_t base = 0, slide64;
    uint32_t slide;
    uint8_t *work;
    char err[256];
    leonida_plan_stats st;
    uint8_t h[32];
    int i, got = 0, rc;

    for (i = 0; i < 60; i++) {
        if (pd_find_base(pid, &base)) { got = 1; break; }
        sleep_ms(100);
    }
    if (!got) { dlog("game pid %u: executable mapping not found yet", pid); return 0; }
    if (base < LEONIDA_GAME_BASE) { dlog("unexpected game base %#llx", (unsigned long long)base); return 0; }
    slide64 = base - LEONIDA_GAME_BASE;
    if (slide64 >= 0x80000000ull) { dlog("unexpected game base %#llx (slide too large for the pipeline)", (unsigned long long)base); return 0; }
    slide = (uint32_t)slide64;
    dlog("GTA VI pid %u: base %#llx, slide %#x", pid, (unsigned long long)base, slide);

    apply_early_vipatches(pid, slide);

    work = (uint8_t *)malloc(g_src_len);
    if (!work) { dlog("rebase: out of memory"); return 0; }
    memcpy(work, g_src, g_src_len);
    rc = leonida_apply_plan(work, g_src_len, LEONIDA_PLAN, LEONIDA_PLAN_SIZE, slide, &st, err, sizeof err);
    if (rc != 0) { dlog("rebase FAILED: %s", err); free(work); return 0; }
    sha256(work, g_src_len, h);
    dlog("loader rebuilt for this launch: %u bytes, ops abs %u add32 %u add64 %u sub32 %u seal %u, sha256 %02x%02x%02x%02x...",
         (unsigned)g_src_len, st.abs_ops, st.add32_ops, st.add64_ops, st.sub32_ops, st.seal_ops, h[0], h[1], h[2], h[3]);
    save_rebuilt(work, g_src_len);
    rc = send_loader(work, g_src_len);
    free(work);
    if (rc != 0) { dlog("loader send FAILED (elfldr :%d not reachable?)", ELFLDR_PORT); return 0; }
    dlog("loader sent to elfldr :%d", ELFLDR_PORT);
    sleep_ms(4000);
    patch_menu_open(pid, slide);
    sleep_ms(3000);
    log_loader_tail();
    return 1;
}

/* ---------------- main ---------------- */

static int read_pid_file(void) {
    FILE *f = fopen(PID_PATH, "r");
    long p;
    if (!f) return 0;
    if (fscanf(f, "%ld", &p) != 1) p = 0;
    fclose(f);
    return (int)p;
}

static int pid_in_list(uint32_t pid, const uint32_t *list, int n) {
    int i;
    for (i = 0; i < n; i++) if (list[i] == pid) return 1;
    return 0;
}

static uint32_t find_new_payload_pid(uint32_t mypid, const uint32_t *before, int nbefore) {
    proc_info procs[512];
    int n = pd_proclist(procs, 512);
    int i;
    if (n < 0) return 0;
    for (i = 0; i < n; i++) {
        if (procs[i].pid != mypid && strcmp(procs[i].name, "payload.elf") == 0 &&
            !pid_in_list(procs[i].pid, before, nbefore))
            return procs[i].pid;
    }
    return 0;
}

int main(void) {
    uint32_t mypid = (uint32_t)getpid();
    uint32_t last_pid = 0, last_other = 0;
    uint32_t our_loader_pid = 0;
    int rearms = 0;
    int offline = 0;
    int i;

    mkdir(WORKDIR, 0777);
    {
        /* keep the log small: rotate once at 1 MB (single .1 file) */
        FILE *t = fopen(LOG_PATH, "rb");
        if (t) {
            fseek(t, 0, SEEK_END);
            if (ftell(t) > 1024 * 1024) { rename(LOG_PATH, LOG_PATH ".1"); }
            fclose(t);
        }
    }
    g_log = fopen(LOG_PATH, "a");
    if (!g_log) g_log = stderr;

    dlog("=== leonida1423d v%s starting (pid %u) ===", VERSION, mypid);

    /* single instance: a live pid in daemon.pid means another daemon is already running */
    {
        int oldpid = read_pid_file();
        if (oldpid > 0 && (uint32_t)oldpid != mypid) {
            proc_info procs[512];
            int n = -1;
            for (i = 0; i < 10 && n < 0; i++) {
                n = pd_proclist(procs, 512);
                if (n < 0) sleep_ms(1000);
            }
            for (i = 0; i < n; i++) {
                if (procs[i].pid == (uint32_t)oldpid) {
                    dlog("another daemon is already running (pid %d) - exiting", oldpid);
                    return 0;
                }
            }
        }
    }
    {
        FILE *f = fopen(PID_PATH, "w");
        if (f) { fprintf(f, "%u\n", mypid); fclose(f); }
    }

    if (leonida_plan_check(LEONIDA_PLAN, LEONIDA_PLAN_SIZE) != 0) {
        dlog("FATAL: embedded rebase plan is corrupt");
        return 1;
    }
    if (load_source() != 0) return 1;

    dlog("waiting for GTA VI (eboot.bin, %s) ... launch the game and load into Story Mode", LEONIDA_GTA_TITLE_ID);

    for (;;) {
        proc_info procs[512];
        uint32_t eb[8], pl[32];
        int neb = 0, npl = 0;
        int n = pd_proclist(procs, 512);
        if (n < 0) {
            if (!offline) {
                dlog("cannot reach ps5debug on 127.0.0.1:%d - is ps5debug-NG running?", PROCD_PORT);
                offline = 1;
            }
            sleep_ms(3000);
            continue;
        }
        offline = 0;
        for (i = 0; i < n; i++) {
            if (strcmp(procs[i].name, "eboot.bin") == 0) {
                char title[16];
                int t = pd_proc_title(procs[i].pid, title);
                if (t == 1 && strcmp(title, LEONIDA_GTA_TITLE_ID) != 0) {
                    if (procs[i].pid != last_other) {
                        dlog("ignoring pid %u: %s (not GTA VI) - only %s is handled",
                             procs[i].pid, title, LEONIDA_GTA_TITLE_ID);
                        last_other = procs[i].pid;
                    }
                } else if (neb < 8) {
                    eb[neb++] = procs[i].pid;
                }
            } else if (procs[i].pid != mypid && strcmp(procs[i].name, "payload.elf") == 0) {
                if (npl < 32) pl[npl++] = procs[i].pid;
            }
        }

        if (neb == 0) {
            if (last_pid != 0) {
                dlog("GTA VI closed - waiting for the next launch ...");
                last_pid = 0;
            }
            sleep_ms(150);
            continue;
        }

        if (eb[0] == last_pid) {
            if (our_loader_pid != 0 && !pid_in_list(our_loader_pid, pl, npl) && rearms < 3) {
                rearms++;
                dlog("our loader pid %u exited while GTA VI is still open, sending it again (%d/3)", our_loader_pid, rearms);
                if (attach(eb[0]))
                    our_loader_pid = find_new_payload_pid(mypid, pl, npl);
            }
            sleep_ms(2000);
            continue;
        }

        /* Only stop our own previous LeonidaLoader process, never other payload.elf daemons (e.g. ViceTuner) */
        if (our_loader_pid != 0 && pid_in_list(our_loader_pid, pl, npl)) {
            int ok = pm_kill(our_loader_pid);
            dlog("old loader pid %u: %s", our_loader_pid, ok ? "stopped via Payload Manager" : "could not stop (continuing anyway)");
            our_loader_pid = 0;
            sleep_ms(300);
        }

        if (attach(eb[0])) {
            our_loader_pid = find_new_payload_pid(mypid, pl, npl);
            if (our_loader_pid)
                dlog("tracked LeonidaLoader pid %u", our_loader_pid);
            last_pid = eb[0];
            rearms = 0;
        }
        sleep_ms(500);
    }
}
