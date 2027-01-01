#pragma once

#include <cstdint>

#ifdef __cplusplus
extern "C" {
#endif

#define EDGE_HLE_NUM_OPCODES 47u
#define EDGE_HLE_BASE_OPCODE_MASK 0x04A080085591ULL
#define EDGE_HLE_PHASE2_OPCODE_MASK 0x000064EA8318D7B1ULL
#define EDGE_HLE_PHASE3_OPCODE_MASK 0x000064EEFF18D7BFULL
#define EDGE_HLE_BLEND_BUF_SIZE 65536u
#define EDGE_HLE_BS_SD_SIZE 1024u
#define EDGE_HLE_MAX_STREAMS 8u
#define EDGE_HLE_MAX_UNIFORM_TABLES 16u
#define EDGE_HLE_MAX_RELOCS 16u
#define EDGE_HLE_STAGE_CAPACITY 30720u /* 0x7800 */
#define EDGE_HLE_MAX_VERTS 4096u
#define EDGE_HLE_MAX_SKIN_MATS 512u
#define EDGE_HLE_MAX_SKIN_STREAM_BYTES 16384u
#define EDGE_HLE_MAX_SKIN_S3_FLOATS 16384u
#define EDGE_HLE_MAX_OCCLUDERS 64u

typedef struct EdgeDmaListEntry {
    uint32_t size;
    uint32_t ea;
} EdgeDmaListEntry;

typedef struct EdgeRingReserveReq {
    uint32_t ring_or_shared_ea; /* outInfo + 0x10 */
    uint32_t spu_id;
    uint32_t req_bytes;         /* raw staged chunk bytes (align up to 128 B) */
    uint32_t is_ring_mode;      /* 1 = per-SPU ring (jts_tail_ea != 0), 0 = shared atomic */
    uint32_t ring_start_ea;
    uint32_t ring_end_ea;
    uint32_t ring_current_ea;
    uint32_t ring_label_ea;
} EdgeRingReserveReq;

typedef struct EdgeRingReserveRes {
    uint32_t alloc_ea;       /* 0 if shared atomic allocation overflowed */
    uint32_t new_current_ea; /* updated ring currentEa (ring mode) */
} EdgeRingReserveRes;

typedef struct EdgeHostOps {
    void* user;
    bool (*read_ea)(void* user, uint32_t ea, void* dst, uint32_t size);
    bool (*read_dma_list)(void* user, const EdgeDmaListEntry* entries, uint32_t count, void* dst);
    bool (*write_ea)(void* user, uint32_t ea, const void* src, uint32_t size);
    bool (*reserve_ring)(void* user, const EdgeRingReserveReq* req, EdgeRingReserveRes* res);
    bool (*write_rsx_patch)(void* user, uint32_t ea, const void* src, uint32_t size, bool is_tail);
    void (*on_input_consumed)(void* user);
} EdgeHostOps;

typedef struct EdgeJobInput {
    const uint8_t* input_buf;
    uint32_t input_size;
    uint32_t spu_id;
    uint64_t pre_scanned_mask;
} EdgeJobInput;

typedef enum EdgeJobStatus {
    EDGE_HLE_OK = 0,
    EDGE_HLE_UNSUPPORTED_OPCODE = 1,
    EDGE_HLE_OCCLUDED = 2,
    EDGE_HLE_ALLOC_FAILED = 3,
    EDGE_HLE_ERROR = 4
} EdgeJobStatus;

typedef struct EdgeJobResult {
    EdgeJobStatus status;
    uint32_t num_verts;
    uint32_t num_active_verts;
    uint32_t num_idx_in;
    uint32_t num_idx_out;
    uint32_t output_ea;
    uint32_t output_bytes;
    uint32_t op_count;
    uint64_t op_mask;
    uint8_t err_op;
    uint8_t err_flags;
    uint16_t err_info;
    uint8_t gpu_offloaded;
    uint8_t gpu_culled;
    uint8_t gpu_skinned;
    uint8_t gpu_blended;
    uint8_t gpu_lod;
} EdgeJobResult;

/* Reusable per-worker scratch workspace (zero heap allocations during job execution). */
typedef struct alignas(64) EdgeWorkspace {
    uint8_t bytecode[4096];
    uint8_t sd0[4096];
    uint8_t sd1[4096];

    /* Staging output buffer (30,720 bytes max per flush chunk, matching 0x0EA70). */
    uint8_t out_stage[EDGE_HLE_STAGE_CAPACITY + 256u];

    /* Unpacked triangle buffer: up to 16384 tris * 4 u16 = 128 KB (native LE: [i0, i1, i2, 0]). */
    alignas(64) uint16_t indices[16384u * 4u];

    /* Screen-space culling scratch per vertex: [sx, sy, z_gt_absw, z_lt_neg_absw_and_negw]. */
    alignas(64) float cull_verts[4096u * 4u];

    /* Uniform vertex attribute scratch pool (each table aligned to 64 B, up to 256 KB). */
    alignas(64) uint8_t uniform_pool[256u * 1024u];

    /* Phase 2: compacted visible vertex map and reverse lookup (op38 / op42) */
    alignas(64) uint16_t vis_verts[EDGE_HLE_MAX_VERTS];
    alignas(64) uint16_t old_to_new[EDGE_HLE_MAX_VERTS];

    /* Phase 2: morph target vertex indices (op20 / op35) */
    alignas(64) uint16_t morph_targets[EDGE_HLE_MAX_VERTS];

    /* Phase 2: Linear Blend Skinning buffers (op24 / op25 / op33) */
    alignas(64) float skin_mats[EDGE_HLE_MAX_SKIN_MATS * 12u]; /* 3x4 row-major matrices */
    alignas(64) uint8_t skin_s0[EDGE_HLE_MAX_SKIN_STREAM_BYTES];
    alignas(64) uint16_t skin_s1[EDGE_HLE_MAX_SKIN_STREAM_BYTES];
    alignas(64) uint16_t skin_s2[EDGE_HLE_MAX_SKIN_STREAM_BYTES];
    alignas(64) float skin_s3[EDGE_HLE_MAX_SKIN_S3_FLOATS];

    /* Phase 2: occlusion / lighting metadata (op45 / op46) */
    alignas(64) float light_positions[16u * 4u];
    alignas(64) float occluder_mats[EDGE_HLE_MAX_OCCLUDERS * 16u];

    /* Phase 3: Blendshape ping-pong DMA buffer, descriptor, and affected vertex list */
    alignas(64) uint8_t blend_buf[EDGE_HLE_BLEND_BUF_SIZE + 8u];
    uint8_t bs_sd[EDGE_HLE_BS_SD_SIZE];
    alignas(64) uint16_t bs_verts[EDGE_HLE_MAX_VERTS];
} EdgeWorkspace;

/* Scans big-endian EDGE VM bytecode and returns a 47-bit mask of present opcodes. */
uint64_t edge_hle_scan_opcode_mask(const uint8_t* input_buf, uint32_t input_size);

/* Returns true if every opcode bit in opcode_mask is supported by the HLE engine. */
bool edge_hle_can_handle(uint64_t opcode_mask);

/* Executes a supported EDGE geometry job using native C++ + AVX2/FMA. */
EdgeJobResult edge_hle_run_job(const EdgeJobInput* job, const EdgeHostOps* ops, EdgeWorkspace* ws);

typedef struct EdgeAabbDiag {
    uint64_t no_cull;
    uint64_t no_pos;
    uint64_t op9_ok;
    uint64_t op9_skip;
    uint64_t bad_q;
    uint64_t straddle_w;
    uint64_t inside;
    uint64_t cul_tris0;
    uint64_t cul_w;
    uint64_t cul_z;
    uint64_t cul_xy;
} EdgeAabbDiag;

void edge_hle_get_aabb_diag(EdgeAabbDiag* out);

#ifdef __cplusplus
}
#endif
