#ifndef LEONIDA_PLAN_APPLY_H
#define LEONIDA_PLAN_APPLY_H

#include <stddef.h>
#include <stdint.h>

#define PLAN_ABS   0   /* u32 off, u32 len, bytes[len]                */
#define PLAN_ADD32 1   /* u32 off, u32 base  -> u32 at off = base + slide */
#define PLAN_ADD64 2   /* u32 off, u64 base  -> u64 at off = base + slide */
#define PLAN_SUB32 3   /* u32 off, u32 base  -> u32 at off = base - slide */
#define PLAN_SEAL  4   /* u32 digest_fo, u32 hash_fo, u32 hash_len, u32 blob_fo,
                          u32 salt, u32 plain_len, bytes plain[plain_len]  */
#define PLAN_MAGIC "L1423PL1"
#define PLAN_MAGIC_LEN 8
#define PLAN_SEAL_FNV 0x87569d75u

typedef struct {
    uint32_t abs_ops, add32_ops, add64_ops, sub32_ops, seal_ops;
} leonida_plan_stats;

/* Check the header magic and the sha256 footer of an encoded plan. 0 = ok. */
int leonida_plan_check(const uint8_t *plan, size_t plan_len);

/* Replay the plan on buf (the official loader image) with the runtime slide.
   Returns 0 on success; on failure returns -1 and writes a reason to err. */
int leonida_apply_plan(uint8_t *buf, size_t len, const uint8_t *plan, size_t plan_len, uint32_t slide,
                       leonida_plan_stats *st, char *err, size_t errlen);

#endif
