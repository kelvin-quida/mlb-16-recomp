#pragma once
#include <string.h>

/* E92C repeats a CWX/SHUFB word store. Keep the last scalar iteration
 * so that r68..71 include the actual previous quadword on exit. */
static inline void mlb16_edge_fill_prefix(spu_context *ctx)
{
#if defined(SPU_FAST_FP) && !defined(SPU_RAW_LS) && !defined(SPU_LS_DIAG)
    const uint32_t off = ctx->gpr[15]._u32[0];
    const uint32_t size = ctx->gpr[6]._u32[0] - off;
    const uint32_t base = (ctx->gpr[83]._u32[0] + off) & SPU_LS_MASK;
    if (((base | size) & 3) || size < 16 || size > SPU_LS_SIZE - base)
        return;
    const uint32_t word = SPU_BSWAP32(ctx->gpr[7]._u32[0]);
    const uint32_t prefix = size - 4;
    uint8_t *dst = ctx->ls_store + base;
    if (!word) memset(dst, 0, prefix);
    else for (uint32_t i = 0; i < prefix; i += 4)
        memcpy(dst + i, &word, sizeof word);
    for (int i = 0; i < 4; ++i) ctx->gpr[15]._u32[i] += prefix;
#else
    (void)ctx;
#endif
}
