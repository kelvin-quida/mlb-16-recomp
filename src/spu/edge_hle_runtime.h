#pragma once

#include "spu_context.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Intercepts jobmod_8985f4aa5d54_eF5B8_spu_func_00010700 (Edge Geometry VM).
 * Returns 1 if the job was executed natively (caller should SPU_RET(ctx)),
 * or 0 to fall back transparently to the lifted SPU VM with untouched state. */
int edge_hle_runtime_try_vm(spu_context* ctx);

#ifdef __cplusplus
}
#endif
