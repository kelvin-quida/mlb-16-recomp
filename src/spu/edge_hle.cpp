#include "edge_hle.h"
#include "rsx_d3d12_edge_gpu.h"

#ifdef _WIN32
extern "C" void rsx_d3d12_backend_ignore_main_rt_sync_label(uint32_t sem_offset);
#endif

#include <immintrin.h>

#include <algorithm>
#include <atomic>
#include <bit>
#include <cfloat>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>

namespace {

inline void note_edge_ring_label(uint32_t ring_label_ea) noexcept {
#ifdef _WIN32
    static std::atomic<uint64_t> s_seen[4]{};
    const uint32_t off = ring_label_ea & 0xFF0u;
    const uint32_t idx = (off >> 4) & 0xFFu;
    const uint64_t bit = 1ull << (idx & 63u);
    if ((s_seen[idx >> 6].load(std::memory_order_relaxed) & bit) == 0u) {
        if ((s_seen[idx >> 6].fetch_or(bit, std::memory_order_relaxed) & bit) == 0u) {
            rsx_d3d12_backend_ignore_main_rt_sync_label(off);
        }
    }
#else
    (void)ring_label_ea;
#endif
}

/* Opcode lengths in 16-bit halfwords from SPU LS 0x14740 (47 opcodes). */
constexpr uint8_t kOpcodeLenHw[EDGE_HLE_NUM_OPCODES] = {
    1, 2, 2, 1,  2, 2, 4, 4,
    3, 4, 2, 3,  4, 7, 2, 2,
    2, 3, 2, 2,  3, 4, 2, 3,
    10, 3, 4, 3, 2, 3, 1, 1,
    1, 1, 1, 1,  1, 1, 1, 1,
    2, 1, 1, 2,  1, 2, 1,
};

/* Output format scale/bias tables from SPU LS 0x137D0 / 0x137B0. */
constexpr float kOutFmtScale[8] = {
    1.0f, 1.0f, 32767.5f, 1.0f, 1.0f, 255.0f, 1.0f, 1.0f,
};
constexpr float kOutFmtBias[8] = {
    0.0f, 0.0f, -0.5f, 0.0f, 0.0f, 0.5f, 0.5f, 0.0f,
};

/* MSAA 4x4 subpixel sample lookup table from SPU LS 0x14540..0x1463F. */
constexpr uint32_t kMsaa4SubpixelTable[16][4] = {
    {0x060504FFu, 0xFFFFFFFFu, 0xFFFFFF03u, 0x02010007u},
    {0x020100FFu, 0xFFFFFFFFu, 0xFFFFFF07u, 0x06050403u},
    {0x040302FFu, 0xFFFFFFFFu, 0xFFFFFF01u, 0x00070605u},
    {0x000706FFu, 0xFFFFFFFFu, 0xFFFFFF05u, 0x04030201u},
    {0x06050403u, 0x02010007u, 0x06050403u, 0x02010007u},
    {0x02010007u, 0x06050403u, 0x02010007u, 0x06050403u},
    {0x04030201u, 0x00070605u, 0x04030201u, 0x00070605u},
    {0x00070605u, 0x04030201u, 0x00070605u, 0x04030201u},
    {0x02010003u, 0x02010007u, 0x06050403u, 0x02010003u},
    {0x02010007u, 0x06050403u, 0x02010001u, 0x00050403u},
    {0x00030201u, 0x00070605u, 0x04030201u, 0x00030201u},
    {0x00050405u, 0x04030201u, 0x00070603u, 0x02010001u},
    {0x02010003u, 0x02010003u, 0x02010003u, 0x02010003u},
    {0x02010001u, 0x00050403u, 0x02010001u, 0x00050403u},
    {0x00030201u, 0x00030201u, 0x00030201u, 0x00030201u},
    {0x00050403u, 0x02010001u, 0x00050403u, 0x02010001u},
};

/* Matches SPU FP environment: round-toward-zero, flush-to-zero, denormals-are-zero. */
struct MxcsrGuard {
    unsigned int saved;
    MxcsrGuard() noexcept : saved(_mm_getcsr()) {
        unsigned int v = saved;
        v &= ~_MM_ROUND_MASK;
        v |= _MM_ROUND_TOWARD_ZERO | _MM_FLUSH_ZERO_ON | _MM_DENORMALS_ZERO_ON;
        _mm_setcsr(v);
    }
    ~MxcsrGuard() noexcept {
        _mm_setcsr(saved);
    }
    MxcsrGuard(const MxcsrGuard&) = delete;
    MxcsrGuard& operator=(const MxcsrGuard&) = delete;
};

inline uint16_t bswap16(uint16_t v) noexcept {
    return static_cast<uint16_t>((v >> 8) | (v << 8));
}

inline uint32_t bswap32(uint32_t v) noexcept {
    return ((v & 0x000000FFu) << 24) |
           ((v & 0x0000FF00u) << 8) |
           ((v & 0x00FF0000u) >> 8) |
           ((v & 0xFF000000u) >> 24);
}

inline uint64_t bswap64(uint64_t v) noexcept {
    return ((v & 0x00000000000000FFULL) << 56) |
           ((v & 0x000000000000FF00ULL) << 40) |
           ((v & 0x0000000000FF0000ULL) << 24) |
           ((v & 0x00000000FF000000ULL) << 8) |
           ((v & 0x000000FF00000000ULL) >> 8) |
           ((v & 0x0000FF0000000000ULL) >> 24) |
           ((v & 0x00FF000000000000ULL) >> 40) |
           ((v & 0xFF00000000000000ULL) >> 56);
}

inline uint16_t rd_be16(const uint8_t* p) noexcept {
    uint16_t v;
    std::memcpy(&v, p, 2);
    return bswap16(v);
}

inline uint32_t rd_be32(const uint8_t* p) noexcept {
    uint32_t v;
    std::memcpy(&v, p, 4);
    return bswap32(v);
}

inline uint64_t rd_be64(const uint8_t* p) noexcept {
    uint64_t v;
    std::memcpy(&v, p, 8);
    return bswap64(v);
}

inline float rd_be_f32(const uint8_t* p) noexcept {
    return std::bit_cast<float>(rd_be32(p));
}

inline void wr_be16(uint8_t* p, uint16_t v) noexcept {
    uint16_t b = bswap16(v);
    std::memcpy(p, &b, 2);
}

inline void wr_be32(uint8_t* p, uint32_t v) noexcept {
    uint32_t b = bswap32(v);
    std::memcpy(p, &b, 4);
}

/* SPU frest + fi style reciprocal clamped below FLT_MAX. */
inline float s_rcp_f32(float x) noexcept {
    return (x == 0.0f) ? FLT_MAX : (1.0f / x);
}

/* Matches SPU_FAST_FP spu_frsqest_fi: _mm_min_ps(_mm_rsqrt_ps(abs(x)), FLT_MAX). */
inline __m128 sse_frsqest_fi(__m128 v) noexcept {
    const __m128 v_abs = _mm_castsi128_ps(_mm_set1_epi32(0x7FFFFFFF));
    const __m128 v_fltmax = _mm_set1_ps(FLT_MAX);
    return _mm_min_ps(_mm_rsqrt_ps(_mm_and_ps(v, v_abs)), v_fltmax);
}

/* Matches SPU frest + 1 NR refinement step (0xC5B8 / 0x0AF98 reciprocal). */
inline __m128 sse_frest_fi(__m128 x) noexcept {
    const __m128 v_fltmax = _mm_set1_ps(FLT_MAX);
    const __m128 r = _mm_min_ps(_mm_rcp_ps(x), v_fltmax);
    const __m128 res = _mm_fmadd_ps(_mm_fnmadd_ps(x, r, _mm_set1_ps(1.0f)), r, r);
    return _mm_min_ps(res, v_fltmax);
}

/* SPU 1-NR rsqrt refinement matching 0x5F80 / 0xC5B8. */
inline __m128 sse_rsqrt_1nr(__m128 x) noexcept {
    const __m128 e = sse_frsqest_fi(x);
    const __m128 t = _mm_mul_ps(e, x);
    const __m128 half_e = _mm_mul_ps(e, _mm_set1_ps(-0.5f));
    const __m128 err = _mm_fnmadd_ps(e, t, _mm_set1_ps(1.0f));
    return _mm_fnmadd_ps(half_e, err, e);
}

/* Rotates a 4-vertex SoA direction block by unit quaternion (qx, qy, qz, qw),
 * preserves .w, and scales xyz by per-vertex out_scale[0..3]. */
inline void dqs_rotate_dir4(
    float* tbl_ptr, uint32_t base_v,
    __m128 qx, __m128 qy, __m128 qz, __m128 qw,
    const __m128 out_scale[4]) noexcept {
    const __m128 orig0 = _mm_loadu_ps(tbl_ptr + (base_v + 0u) * 4u);
    const __m128 orig1 = _mm_loadu_ps(tbl_ptr + (base_v + 1u) * 4u);
    const __m128 orig2 = _mm_loadu_ps(tbl_ptr + (base_v + 2u) * 4u);
    const __m128 orig3 = _mm_loadu_ps(tbl_ptr + (base_v + 3u) * 4u);
    __m128 dx = orig0, dy = orig1, dz = orig2, dw = orig3;
    _MM_TRANSPOSE4_PS(dx, dy, dz, dw);

    const __m128 ux = _mm_fmadd_ps(qw, dx, _mm_fmsub_ps(qy, dz, _mm_mul_ps(qz, dy)));
    const __m128 uy = _mm_fmadd_ps(qw, dy, _mm_fmsub_ps(qz, dx, _mm_mul_ps(qx, dz)));
    const __m128 uz = _mm_fmadd_ps(qw, dz, _mm_fmsub_ps(qx, dy, _mm_mul_ps(qy, dx)));

    const __m128 two = _mm_set1_ps(2.0f);
    __m128 ox = _mm_fmadd_ps(two, _mm_fmsub_ps(qy, uz, _mm_mul_ps(qz, uy)), dx);
    __m128 oy = _mm_fmadd_ps(two, _mm_fmsub_ps(qz, ux, _mm_mul_ps(qx, uz)), dy);
    __m128 oz = _mm_fmadd_ps(two, _mm_fmsub_ps(qx, uy, _mm_mul_ps(qy, ux)), dz);

    _MM_TRANSPOSE4_PS(ox, oy, oz, dw);
    ox = _mm_blend_ps(_mm_mul_ps(ox, out_scale[0]), orig0, 0x8);
    oy = _mm_blend_ps(_mm_mul_ps(oy, out_scale[1]), orig1, 0x8);
    oz = _mm_blend_ps(_mm_mul_ps(oz, out_scale[2]), orig2, 0x8);
    dw = _mm_blend_ps(_mm_mul_ps(dw, out_scale[3]), orig3, 0x8);
    _mm_storeu_ps(tbl_ptr + (base_v + 0u) * 4u, ox);
    _mm_storeu_ps(tbl_ptr + (base_v + 1u) * 4u, oy);
    _mm_storeu_ps(tbl_ptr + (base_v + 2u) * 4u, oz);
    _mm_storeu_ps(tbl_ptr + (base_v + 3u) * 4u, dw);
}

/* Scalar F16->F32 decode matching IEEE half-float layout (used by op9 fmt=1 if present). */
inline float f16_to_f32(uint16_t h) noexcept {
    const uint32_t sign = (static_cast<uint32_t>(h & 0x8000u)) << 16;
    const uint32_t exp = (h >> 10) & 0x1Fu;
    const uint32_t mant = h & 0x03FFu;
    if (exp == 0u) {
        if (mant == 0u) {
            return std::bit_cast<float>(sign);
        }
        return std::bit_cast<float>(sign) * 0.0f + std::ldexpf(static_cast<float>(mant), -24) * (sign ? -1.0f : 1.0f);
    }
    if (exp == 31u) {
        return std::bit_cast<float>(sign | 0x7F800000u | (mant << 13));
    }
    return std::bit_cast<float>(sign | ((exp + 112u) << 23) | (mant << 13));
}

/* Transforms and normalizes a 4-vertex SoA vec3 block by a transposed 3x3 matrix, preserving .w. */
inline void skin_transform_dir4(
    float* tbl_ptr, uint32_t base_v,
    __m128 m00, __m128 m01, __m128 m02,
    __m128 m10, __m128 m11, __m128 m12,
    __m128 m20, __m128 m21, __m128 m22) noexcept {
    __m128 vx = _mm_loadu_ps(tbl_ptr + (base_v + 0u) * 4u);
    __m128 vy = _mm_loadu_ps(tbl_ptr + (base_v + 1u) * 4u);
    __m128 vz = _mm_loadu_ps(tbl_ptr + (base_v + 2u) * 4u);
    __m128 vw = _mm_loadu_ps(tbl_ptr + (base_v + 3u) * 4u);
    _MM_TRANSPOSE4_PS(vx, vy, vz, vw);

    __m128 ox = _mm_fmadd_ps(vx, m00, _mm_mul_ps(vz, m02));
    __m128 oy = _mm_fmadd_ps(vx, m10, _mm_mul_ps(vz, m12));
    __m128 oz = _mm_fmadd_ps(vx, m20, _mm_mul_ps(vz, m22));
    ox = _mm_fmadd_ps(vy, m01, ox);
    oy = _mm_fmadd_ps(vy, m11, oy);
    oz = _mm_fmadd_ps(vy, m21, oz);

    const __m128 len2 = _mm_fmadd_ps(oy, oy, _mm_fmadd_ps(ox, ox, _mm_mul_ps(oz, oz)));
    const __m128 inv = sse_frsqest_fi(len2);
    ox = _mm_mul_ps(ox, inv);
    oy = _mm_mul_ps(oy, inv);
    oz = _mm_mul_ps(oz, inv);

    _MM_TRANSPOSE4_PS(ox, oy, oz, vw);
    _mm_storeu_ps(tbl_ptr + (base_v + 0u) * 4u, ox);
    _mm_storeu_ps(tbl_ptr + (base_v + 1u) * 4u, oy);
    _mm_storeu_ps(tbl_ptr + (base_v + 2u) * 4u, oz);
    _mm_storeu_ps(tbl_ptr + (base_v + 3u) * 4u, vw);
}

/* Reads up to 32 big-endian bits safely without reading past end of input_buf. */
inline uint32_t read_be_bits_safe(const uint8_t* src, uint32_t avail_bytes, uint32_t bit_pos, uint32_t nbits) noexcept {
    uint32_t val = 0;
    for (uint32_t i = 0; i < nbits; ++i) {
        const uint32_t bp = bit_pos + i;
        const uint32_t byte_idx = bp >> 3;
        const uint8_t b = (byte_idx < avail_bytes) ? src[byte_idx] : 0u;
        val = (val << 1) | ((b >> (7u - (bp & 7u))) & 1u);
    }
    return val;
}

/* Fast big-endian bit-field reader (nbits <= 25). */
inline uint32_t read_bits_be(const uint8_t* base, uint32_t avail_bytes, uint32_t bit_pos, uint32_t nbits) noexcept {
    if (nbits == 0u) {
        return 0u;
    }
    const uint32_t byte_off = bit_pos >> 3;
    if (byte_off + 4u <= avail_bytes) {
        const uint32_t w = rd_be32(base + byte_off);
        const uint32_t bit_in_byte = bit_pos & 7u;
        return (w << bit_in_byte) >> (32u - nbits);
    }
    return read_be_bits_safe(base, avail_bytes, bit_pos, nbits);
}

/* Stores 4 AVX2 SoA float vectors (8 vertices) as 8 contiguous AoS float4s. */
inline void store_soa4_to_aos(float* dst, __m256 x, __m256 y, __m256 z, __m256 w) noexcept {
    const __m256 t0 = _mm256_unpacklo_ps(x, y);
    const __m256 t1 = _mm256_unpackhi_ps(x, y);
    const __m256 t2 = _mm256_unpacklo_ps(z, w);
    const __m256 t3 = _mm256_unpackhi_ps(z, w);

    const __m256 r0 = _mm256_shuffle_ps(t0, t2, _MM_SHUFFLE(1, 0, 1, 0)); // v0, v4
    const __m256 r1 = _mm256_shuffle_ps(t0, t2, _MM_SHUFFLE(3, 2, 3, 2)); // v1, v5
    const __m256 r2 = _mm256_shuffle_ps(t1, t3, _MM_SHUFFLE(1, 0, 1, 0)); // v2, v6
    const __m256 r3 = _mm256_shuffle_ps(t1, t3, _MM_SHUFFLE(3, 2, 3, 2)); // v3, v7

    _mm_storeu_ps(dst + 0,  _mm256_castps256_ps128(r0));
    _mm_storeu_ps(dst + 4,  _mm256_castps256_ps128(r1));
    _mm_storeu_ps(dst + 8,  _mm256_castps256_ps128(r2));
    _mm_storeu_ps(dst + 12, _mm256_castps256_ps128(r3));
    _mm_storeu_ps(dst + 16, _mm256_extractf128_ps(r0, 1));
    _mm_storeu_ps(dst + 20, _mm256_extractf128_ps(r1, 1));
    _mm_storeu_ps(dst + 24, _mm256_extractf128_ps(r2, 1));
    _mm_storeu_ps(dst + 28, _mm256_extractf128_ps(r3, 1));
}

/* Loads 8 contiguous AoS float4s into 4 AVX2 SoA vectors. */
inline void load_aos_to_soa4(const float* src, __m256& x, __m256& y, __m256& z, __m256& w) noexcept {
    const __m256 row04 = _mm256_insertf128_ps(_mm256_castps128_ps256(_mm_loadu_ps(src + 0)),  _mm_loadu_ps(src + 16), 1);
    const __m256 row15 = _mm256_insertf128_ps(_mm256_castps128_ps256(_mm_loadu_ps(src + 4)),  _mm_loadu_ps(src + 20), 1);
    const __m256 row26 = _mm256_insertf128_ps(_mm256_castps128_ps256(_mm_loadu_ps(src + 8)),  _mm_loadu_ps(src + 24), 1);
    const __m256 row37 = _mm256_insertf128_ps(_mm256_castps128_ps256(_mm_loadu_ps(src + 12)), _mm_loadu_ps(src + 28), 1);

    const __m256 t0 = _mm256_unpacklo_ps(row04, row15); // [x0,x1,y0,y1 | x4,x5,y4,y5]
    const __m256 t1 = _mm256_unpackhi_ps(row04, row15); // [z0,z1,w0,w1 | z4,z5,w4,w5]
    const __m256 t2 = _mm256_unpacklo_ps(row26, row37); // [x2,x3,y2,y3 | x6,x7,y6,y7]
    const __m256 t3 = _mm256_unpackhi_ps(row26, row37); // [z2,z3,w2,w3 | z6,z7,w6,w7]

    x = _mm256_shuffle_ps(t0, t2, _MM_SHUFFLE(1, 0, 1, 0));
    y = _mm256_shuffle_ps(t0, t2, _MM_SHUFFLE(3, 2, 3, 2));
    z = _mm256_shuffle_ps(t1, t3, _MM_SHUFFLE(1, 0, 1, 0));
    w = _mm256_shuffle_ps(t1, t3, _MM_SHUFFLE(3, 2, 3, 2));
}

/* Exact SPU cflts(val * 2^(173 - bias), saturate to [INT32_MIN, INT32_MAX]). */
inline __m256i avx_cflts_scaled(__m256 scaled) noexcept {
    const __m256 fmax_i = _mm256_set1_ps(2147483648.0f);
    const __m256 fcap_i = _mm256_set1_ps(2147483520.0f); // largest f32 < 2^31
    const __m256 fmin_i = _mm256_set1_ps(-2147483648.0f);
    const __m256 ovf_pos = _mm256_cmp_ps(scaled, fmax_i, _CMP_GE_OQ);
    const __m256 clamped = _mm256_min_ps(_mm256_max_ps(scaled, fmin_i), fcap_i);
    __m256i iv = _mm256_cvttps_epi32(clamped);
    // Replace positive overflows with exact 0x7FFFFFFF (matters for shifts < 8 or bitmasks).
    iv = _mm256_blendv_epi8(iv, _mm256_set1_epi32(0x7FFFFFFF), _mm256_castps_si256(ovf_pos));
    return iv;
}

/* Exact SPU f32->f16 conversion matching 0x7540. */
inline __m256i avx_f32_to_f16_spu(__m256 vf) noexcept {
    const __m256i u = _mm256_castps_si256(vf);
    const __m256i hi = _mm256_srli_epi32(u, 16);
    const __m256i exp_chk = _mm256_and_si256(hi, _mm256_set1_epi32(0x7800));
    const __m256i is_ovf = _mm256_cmpgt_epi32(exp_chk, _mm256_set1_epi32(0x4000));
    const __m256i is_udf = _mm256_cmpgt_epi32(_mm256_set1_epi32(0x3800), exp_chk);
    const __m256i shifted = _mm256_and_si256(_mm256_srli_epi32(_mm256_slli_epi32(u, 3), 16), _mm256_set1_epi32(0x3FFF));
    const __m256i mid = _mm256_or_si256(_mm256_and_si256(hi, _mm256_set1_epi32(0xC000)), shifted);
    __m256i res = _mm256_andnot_si256(is_udf, mid);
    res = _mm256_blendv_epi8(res, _mm256_set1_epi32(0x7BFF), is_ovf);
    return res;
}

struct EdgeUniformSlot {
    uint8_t aid;
    bool is_compacted;
    float* ptr;
};

struct EdgeHleContext {
    uint32_t spu_id = 0;

    /* Geometry counts */
    uint32_t num_verts = 0;
    uint32_t num_active_verts = 0;
    uint32_t lod_start_vert = 0;
    uint32_t lod_morph_count = 0;
    uint32_t num_idx_in = 0;
    uint32_t num_idx_out = 0;
    uint32_t seam_idx = 0;

    /* outInfo (populated by op4) */
    uint8_t rsx_attr_slot_ids[16]{};
    uint32_t ring_or_shared_ea = 0;
    uint32_t rsx_base_ea = 0;
    uint32_t vis_check_ea = 0;
    uint32_t jts_head_ea = 0;
    uint32_t jts_head_size = 0;
    uint32_t jts_tail_ea = 0;
    bool is_ring_mode = false;
    uint32_t ring_start_ea = 0;
    uint32_t ring_end_ea = 0;
    uint32_t ring_current_ea = 0;
    uint32_t ring_label_ea = 0;

    /* Viewport / culling (populated by op5, op14, op15) */
    bool op5_disable_backface = false;
    bool has_vp = false;
    uint8_t cull_mode = 0;
    uint8_t front_face = 0;
    uint8_t no_clip = 0;
    uint16_t s_left = 0;
    uint16_t s_right = 0;
    uint16_t s_top = 0;
    uint16_t s_bot = 0;
    float mvp[16]{};
    float vpt[4]{}; // vsx, vox, vsy, voy
    bool has_local_mat = false;
    float local_mat[16]{};

    /* Morphing (populated by op19 / op20) */
    uint16_t mat_off = 0;
    float morph_weight = 1.0f;
    bool has_morph_targets = false;
    uint32_t morph_target_count = 0;

    /* Linear Blend Skinning / DQS state (populated by op24 / op25) */
    bool has_skin_streams = false;
    bool skin_is_dq = false;
    uint32_t skin_s0_len = 0;
    uint32_t skin_s1_cnt = 0;
    uint32_t skin_s2_cnt = 0;
    uint32_t skin_s3_cnt = 0;
    uint32_t skin_mat_count = 0;
    uint16_t err_info = 0;

    /* Vertex compaction state (populated by op38) */
    bool has_vis_verts = false;
    uint32_t vis_vert_count = 0;

    /* Blendshape ping-pong / descriptor state (populated by op26..op28) */
    bool has_blend_buf = false;
    uint32_t bs_sd_size = 0;
    uint32_t bs_vert_count = 0;

    /* Occlusion state (populated by op45 / op46) */
    uint32_t num_occluders = 0;

    /* Stream descriptors sizes */
    uint32_t sd0_size = 0;
    uint32_t sd1_size = 0;

    /* Uniform attribute tables */
    EdgeUniformSlot uniform_tables[EDGE_HLE_MAX_UNIFORM_TABLES]{};
    uint32_t ut_count = 0;
    uint32_t pool_used = 0;
    const float* pos_ptr = nullptr;

    /* Staging / output EA tracking */
    uint32_t stage_used = 0;
    bool has_op39 = false;
    bool idx_flushed = false;
    uint32_t idx_stage_off = 0;
    uint32_t idx_ea = 0;
    bool has_stream[EDGE_HLE_MAX_STREAMS]{};
    bool vert_flushed[EDGE_HLE_MAX_STREAMS]{};
    uint32_t vert_stage_off[EDGE_HLE_MAX_STREAMS]{};
    uint32_t vert_ea[EDGE_HLE_MAX_STREAMS]{};
    uint32_t first_output_ea = 0;
    uint32_t total_output_bytes = 0;
};

inline void ensure_blend_buf(EdgeHleContext& ctx, EdgeWorkspace* ws, const EdgeJobInput* job) noexcept {
    if (!ctx.has_blend_buf) {
        const uint32_t init_copy = std::min(job->input_size, EDGE_HLE_BLEND_BUF_SIZE);
        std::memcpy(ws->blend_buf, job->input_buf, init_copy);
        if (init_copy < sizeof(ws->blend_buf)) {
            std::memset(ws->blend_buf + init_copy, 0, sizeof(ws->blend_buf) - init_copy);
        }
        ctx.has_blend_buf = true;
    }
}

inline void resolve_flushed_refs(EdgeHleContext& ctx, uint32_t flushed_ea) noexcept {
    if (ctx.has_op39 && !ctx.idx_flushed) {
        ctx.idx_ea = flushed_ea + ctx.idx_stage_off;
        ctx.idx_flushed = true;
    }
    for (uint32_t s = 0; s < EDGE_HLE_MAX_STREAMS; ++s) {
        if (ctx.has_stream[s] && !ctx.vert_flushed[s]) {
            ctx.vert_ea[s] = flushed_ea + ctx.vert_stage_off[s];
            ctx.vert_flushed[s] = true;
        }
    }
}

/* Allocates `bytes` aligned up to 64 B from ws->uniform_pool. */
uint8_t* alloc_uniform_bytes(EdgeWorkspace* ws, EdgeHleContext& ctx, uint32_t bytes) noexcept {
    const uint32_t aligned = (bytes + 63u) & ~63u;
    if (ctx.pool_used + aligned > sizeof(ws->uniform_pool)) {
        return nullptr;
    }
    uint8_t* ptr = ws->uniform_pool + ctx.pool_used;
    ctx.pool_used += aligned;
    return ptr;
}

const EdgeUniformSlot* find_uniform_slot(const EdgeHleContext& ctx, uint8_t aid) noexcept {
    for (uint32_t i = 0; i < ctx.ut_count; ++i) {
        if (ctx.uniform_tables[i].aid == aid) {
            return &ctx.uniform_tables[i];
        }
    }
    return nullptr;
}

float* find_mutable_uniform_table(EdgeHleContext& ctx, uint8_t aid) noexcept {
    for (uint32_t i = 0; i < ctx.ut_count; ++i) {
        if (ctx.uniform_tables[i].aid == aid) {
            return ctx.uniform_tables[i].ptr;
        }
    }
    return nullptr;
}

/* Flushes staged bytes to guest memory via reserve_ring + 16 KB DMA-chunked write_ea. */
EdgeJobStatus flush_staging(EdgeHleContext& ctx, EdgeWorkspace* ws, const EdgeHostOps* ops, uint32_t* out_ea) noexcept {
    if (ctx.stage_used == 0u) {
        *out_ea = 0u;
        return EDGE_HLE_OK;
    }

    EdgeRingReserveReq req{};
    req.ring_or_shared_ea = ctx.ring_or_shared_ea;
    req.spu_id = ctx.spu_id;
    req.req_bytes = ctx.stage_used;
    req.is_ring_mode = ctx.is_ring_mode ? 1u : 0u;
    req.ring_start_ea = ctx.ring_start_ea;
    req.ring_end_ea = ctx.ring_end_ea;
    req.ring_current_ea = ctx.ring_current_ea;
    req.ring_label_ea = ctx.ring_label_ea;

    EdgeRingReserveRes res{};
    if (!ops->reserve_ring(ops->user, &req, &res) || res.alloc_ea == 0u) {
        if (ctx.jts_head_ea != 0u) {
            const uint8_t zeros[4]{};
            ops->write_rsx_patch(ops->user, ctx.jts_head_ea, zeros, 4u, false);
        }
        return EDGE_HLE_ALLOC_FAILED;
    }

    ctx.ring_current_ea = res.new_current_ea;
    const uint32_t dma_bytes = (ctx.stage_used + 15u) & ~15u;
    if (dma_bytes > ctx.stage_used) {
        std::memset(ws->out_stage + ctx.stage_used, 0, dma_bytes - ctx.stage_used);
    }

    uint32_t offset = 0;
    while (offset < dma_bytes) {
        const uint32_t chunk = std::min(dma_bytes - offset, 16384u);
        if (!ops->write_ea(ops->user, res.alloc_ea + offset, ws->out_stage + offset, chunk)) {
            return EDGE_HLE_ERROR;
        }
        offset += chunk;
    }

    if (ctx.first_output_ea == 0u) {
        ctx.first_output_ea = res.alloc_ea;
    }
    ctx.total_output_bytes += dma_bytes;
    *out_ea = res.alloc_ea;
    ctx.stage_used = 0u;
    return EDGE_HLE_OK;
}

bool handle_op4(EdgeHleContext& ctx, const EdgeJobInput* job, const EdgeHostOps* ops, uint32_t off, EdgeJobStatus* err_status) noexcept {
    if (off + 144u > job->input_size) {
        *err_status = EDGE_HLE_ERROR;
        return false;
    }
    const uint8_t* oi = job->input_buf + off;
    std::memcpy(ctx.rsx_attr_slot_ids, oi + 0x00, 16);
    ctx.ring_or_shared_ea = rd_be32(oi + 0x10);
    ctx.rsx_base_ea = rd_be32(oi + 0x14);
    ctx.vis_check_ea = rd_be32(oi + 0x18);
    ctx.jts_head_ea = rd_be32(oi + 0x20);
    ctx.jts_head_size = rd_be32(oi + 0x24);
    ctx.jts_tail_ea = rd_be32(oi + 0x28);
    ctx.is_ring_mode = (ctx.jts_tail_ea != 0u);

    if (ctx.is_ring_mode) {
        uint8_t ring_be[16]{};
        const uint32_t hdr_ea = ctx.ring_or_shared_ea + job->spu_id * 16u;
        if (!ops->read_ea(ops->user, hdr_ea, ring_be, 16u)) {
            *err_status = EDGE_HLE_ERROR;
            return false;
        }
        ctx.ring_start_ea = rd_be32(ring_be + 0);
        ctx.ring_end_ea = rd_be32(ring_be + 4);
        ctx.ring_current_ea = rd_be32(ring_be + 8);
        ctx.ring_label_ea = rd_be32(ring_be + 12);
        note_edge_ring_label(ctx.ring_label_ea);
    }

    if (ctx.vis_check_ea != 0u) {
        uint8_t vis_be[4]{};
        if (!ops->read_ea(ops->user, ctx.vis_check_ea, vis_be, 4u)) {
            *err_status = EDGE_HLE_ERROR;
            return false;
        }
        const uint32_t vis_val = rd_be32(vis_be);
        if (vis_val == 0xFFFFFFFFu) {
            // RSX occlusion query not yet written; fall back to SPU 0x4AAC polling loop.
            *err_status = EDGE_HLE_UNSUPPORTED_OPCODE;
            return false;
        }
        if (vis_val == 0u) {
            if (ctx.jts_head_ea != 0u) {
                const uint8_t zeros[4]{};
                ops->write_rsx_patch(ops->user, ctx.jts_head_ea, zeros, 4u, false);
            }
            *err_status = EDGE_HLE_OCCLUDED;
            return false;
        }
    }
    return true;
}

bool handle_op5(EdgeHleContext& ctx, const EdgeJobInput* job, const uint8_t* cmd) noexcept {
    const uint16_t off = rd_be16(cmd + 2);
    if (off >= job->input_size) {
        return false;
    }
    ctx.op5_disable_backface = (job->input_buf[off] != 0u);
    return true;
}

bool handle_op7(EdgeHleContext& ctx, const EdgeJobInput* job, const uint8_t* cmd) noexcept {
    const uint16_t data_off = rd_be16(cmd + 2);
    const uint16_t lod_idx = rd_be16(cmd + 4);
    const uint32_t entry_off = static_cast<uint32_t>(data_off) + static_cast<uint32_t>(lod_idx) * 8u;
    if (entry_off + 8u > job->input_size) {
        return false;
    }
    const uint8_t* entry = job->input_buf + entry_off;
    ctx.lod_start_vert = rd_be16(entry + 0);
    ctx.lod_morph_count = rd_be16(entry + 2);
    ctx.num_verts = ctx.lod_start_vert + ctx.lod_morph_count;
    if (ctx.num_verts > EDGE_HLE_MAX_VERTS) {
        return false;
    }
    ctx.num_active_verts = ctx.num_verts;
    return true;
}

bool handle_op8(EdgeHleContext& ctx, EdgeWorkspace* ws, const EdgeJobInput* job, const uint8_t* cmd) noexcept {
    const uint16_t sd0_off = rd_be16(cmd + 2);
    const uint16_t sd1_off = rd_be16(cmd + 4);
    if (sd0_off + 2u > job->input_size) {
        return false;
    }
    const uint32_t sd0_len = rd_be16(job->input_buf + sd0_off);
    if (sd0_len > sizeof(ws->sd0) || sd0_off + sd0_len > job->input_size) {
        return false;
    }
    std::memcpy(ws->sd0, job->input_buf + sd0_off, sd0_len);
    if (sd0_len < sizeof(ws->sd0)) {
        std::memset(ws->sd0 + sd0_len, 0, sizeof(ws->sd0) - sd0_len);
    }
    ctx.sd0_size = sd0_len;

    if (sd1_off == 0u) {
        std::memset(ws->sd1, 0, sizeof(ws->sd1));
        ctx.sd1_size = 0u;
    } else {
        if (sd1_off + 2u > job->input_size) {
            return false;
        }
        const uint32_t sd1_len = rd_be16(job->input_buf + sd1_off);
        if (sd1_len > sizeof(ws->sd1) || sd1_off + sd1_len > job->input_size) {
            return false;
        }
        std::memcpy(ws->sd1, job->input_buf + sd1_off, sd1_len);
        if (sd1_len < sizeof(ws->sd1)) {
            std::memset(ws->sd1 + sd1_len, 0, sizeof(ws->sd1) - sd1_len);
        }
        ctx.sd1_size = sd1_len;
    }
    return true;
}

bool handle_op9(EdgeHleContext& ctx, EdgeWorkspace* ws, const EdgeJobInput* job, const uint8_t* cmd) noexcept {
    const uint32_t s = static_cast<uint32_t>(cmd[1] >> 3) & 7u;
    const uint32_t src_off = rd_be16(cmd + 2);
    const uint16_t attr_mask = rd_be16(cmd + 4);
    if (4u + s * 2u > ctx.sd0_size) {
        return false;
    }
    const uint16_t s_off = rd_be16(ws->sd0 + 2u + s * 2u);
    if (static_cast<uint32_t>(s_off) + 4u > ctx.sd0_size) {
        return false;
    }
    const uint16_t n_attr = rd_be16(ws->sd0 + s_off);
    const uint16_t stride = rd_be16(ws->sd0 + s_off + 2u);
    if (static_cast<uint32_t>(s_off) + 4u + static_cast<uint32_t>(n_attr) * 4u > ctx.sd0_size) {
        return false;
    }
    if (src_off + ctx.num_verts * static_cast<uint32_t>(stride) > job->input_size) {
        return false;
    }

    const uint32_t n = (((ctx.num_verts + 3u) & ~3u) + 7u) & ~7u;
    const uint8_t* src_base = job->input_buf + src_off;

    for (uint16_t ai = 0; ai < n_attr; ++ai) {
        if ((attr_mask & (1u << ai)) == 0u) {
            continue;
        }
        if (ctx.ut_count >= EDGE_HLE_MAX_UNIFORM_TABLES) {
            return false;
        }
        const uint32_t w = rd_be32(ws->sd0 + s_off + 4u + ai * 4u);
        const uint8_t aid = static_cast<uint8_t>((w >> 24) & 0xFFu);
        const uint8_t fmt = static_cast<uint8_t>((w >> 20) & 0xFu);
        const uint8_t cnt = static_cast<uint8_t>((w >> 16) & 0xFu);
        const uint32_t off = w & 0xFFu;

        float* dst = reinterpret_cast<float*>(alloc_uniform_bytes(ws, ctx, n * 16u));
        if (!dst) {
            return false;
        }
        ctx.uniform_tables[ctx.ut_count++] = EdgeUniformSlot{aid, false, dst};
        if (aid == 1u) {
            ctx.pos_ptr = dst;
        }

        for (uint32_t v = 0; v < n; ++v) {
            dst[v * 4u + 0u] = 0.0f;
            dst[v * 4u + 1u] = 0.0f;
            dst[v * 4u + 2u] = 0.0f;
            dst[v * 4u + 3u] = 1.0f;
        }

        for (uint32_t v = 0; v < ctx.num_verts; ++v) {
            const uint8_t* p = src_base + v * stride + off;
            for (uint8_t c = 0; c < cnt && c < 4u; ++c) {
                switch (fmt) {
                case 0u: // F32
                    dst[v * 4u + c] = rd_be_f32(p + c * 4u);
                    break;
                case 1u: // F16
                    dst[v * 4u + c] = f16_to_f32(rd_be16(p + c * 2u));
                    break;
                case 2u: // I16N
                    dst[v * 4u + c] = static_cast<float>(static_cast<int16_t>(rd_be16(p + c * 2u))) / 32767.0f;
                    break;
                case 3u: // I16
                    dst[v * 4u + c] = static_cast<float>(static_cast<int16_t>(rd_be16(p + c * 2u)));
                    break;
                case 5u: // U8N
                    dst[v * 4u + c] = static_cast<float>(p[c]) / 255.0f;
                    break;
                case 6u: // U8
                    dst[v * 4u + c] = static_cast<float>(p[c]);
                    break;
                default:
                    return false;
                }
            }
        }
    }
    return true;
}

bool handle_op10(EdgeHleContext& ctx, EdgeWorkspace* ws, const EdgeJobInput* job, const uint8_t* cmd) noexcept {
    const uint32_t aidx = static_cast<uint32_t>(cmd[1] >> 4) & 0xFu;
    const uint32_t src_off = rd_be16(cmd + 2);
    const uint32_t desc_off = 8u + aidx * 8u;
    if (desc_off + 8u > ctx.sd1_size || src_off > job->input_size) {
        return false;
    }
    if (ctx.ut_count >= EDGE_HLE_MAX_UNIFORM_TABLES) {
        return false;
    }

    const uint8_t* desc = ws->sd1 + desc_off;
    const uint8_t aid = desc[0];
    const uint8_t flags = static_cast<uint8_t>(desc[1] >> 4);
    const uint8_t cnt = static_cast<uint8_t>(desc[1] & 0xFu);
    const uint16_t qoff = rd_be16(desc + 2);
    const uint32_t bits[4] = {desc[4], desc[5], desc[6], desc[7]};

    const uint8_t* qsrc_buf = (flags & 4u) ? ws->sd1 : ws->sd0;
    const uint32_t qsrc_limit = (flags & 4u) ? sizeof(ws->sd1) : sizeof(ws->sd0);
    const uint32_t needed_q = static_cast<uint32_t>(qoff) + ((flags & 2u) ? (cnt * 8u + 16u) : (cnt * 4u + 16u));
    if (needed_q > qsrc_limit) {
        return false;
    }

    const uint8_t* qbase = qsrc_buf + qoff;
    float scale[4];
    float offset[4];
    uint32_t ibias[4] = {0u, 0u, 0u, 0u};
    for (int k = 0; k < 4; ++k) {
        scale[k] = rd_be_f32(qbase + k * 4);
        offset[k] = rd_be_f32(qbase + cnt * 4u + k * 4);
        if (flags & 2u) {
            ibias[k] = rd_be32(qbase + cnt * 8u + k * 4);
        }
    }

    const uint32_t n = (((ctx.num_verts + 3u) & ~3u) + 7u) & ~7u;
    float* dst = reinterpret_cast<float*>(alloc_uniform_bytes(ws, ctx, n * 16u));
    if (!dst) {
        return false;
    }

    ctx.uniform_tables[ctx.ut_count++] = EdgeUniformSlot{aid, false, dst};
    if (aid == 1u) {
        ctx.pos_ptr = dst;
    }

    const uint32_t stride_bits = bits[0] + bits[1] + bits[2] + bits[3];
    if (stride_bits == 0u) {
        alignas(32) float c8[8];
        for (int k = 0; k < 4; ++k) {
            const float vf = std::bit_cast<float>(0x3F800000u + ibias[k]);
            c8[k] = c8[k + 4] = std::fmaf(vf, scale[k], offset[k]);
        }
        const __m256 vc = _mm256_load_ps(c8);
        for (uint32_t v = 0; v < n; v += 2u) {
            _mm256_storeu_ps(dst + v * 4u, vc);
        }
        return true;
    }

    const uint8_t* src = job->input_buf + src_off;
    const uint32_t avail_bytes = job->input_size - src_off;

    const __m256i v_base = _mm256_set1_epi32(0x3F800000);
    const __m256i v_ib[4] = {
        _mm256_set1_epi32(static_cast<int32_t>(ibias[0])),
        _mm256_set1_epi32(static_cast<int32_t>(ibias[1])),
        _mm256_set1_epi32(static_cast<int32_t>(ibias[2])),
        _mm256_set1_epi32(static_cast<int32_t>(ibias[3])),
    };
    const __m256 v_sc[4] = {
        _mm256_set1_ps(scale[0]), _mm256_set1_ps(scale[1]),
        _mm256_set1_ps(scale[2]), _mm256_set1_ps(scale[3]),
    };
    const __m256 v_of[4] = {
        _mm256_set1_ps(offset[0]), _mm256_set1_ps(offset[1]),
        _mm256_set1_ps(offset[2]), _mm256_set1_ps(offset[3]),
    };
    const uint64_t masks[4] = {
        (bits[0] >= 32u) ? 0xFFFFFFFFULL : ((1ULL << bits[0]) - 1ULL),
        (bits[1] >= 32u) ? 0xFFFFFFFFULL : ((1ULL << bits[1]) - 1ULL),
        (bits[2] >= 32u) ? 0xFFFFFFFFULL : ((1ULL << bits[2]) - 1ULL),
        (bits[3] >= 32u) ? 0xFFFFFFFFULL : ((1ULL << bits[3]) - 1ULL),
    };

    const bool fast_word = (stride_bits <= 57u);
    const uint32_t sh0 = bits[0] ? (64u - bits[0]) : 0u;
    const uint32_t sh1 = bits[1] ? (64u - bits[0] - bits[1]) : 0u;
    const uint32_t sh2 = bits[2] ? (64u - bits[0] - bits[1] - bits[2]) : 0u;
    const uint32_t sh3 = bits[3] ? (64u - bits[0] - bits[1] - bits[2] - bits[3]) : 0u;
    const uint64_t m0 = bits[0] ? masks[0] : 0ULL;
    const uint64_t m1 = bits[1] ? masks[1] : 0ULL;
    const uint64_t m2 = bits[2] ? masks[2] : 0ULL;
    const uint64_t m3 = bits[3] ? masks[3] : 0ULL;

    const __m256i v_bswap32 = _mm256_setr_epi8(
        3, 2, 1, 0, 7, 6, 5, 4, 11, 10, 9, 8, 15, 14, 13, 12,
        3, 2, 1, 0, 7, 6, 5, 4, 11, 10, 9, 8, 15, 14, 13, 12);
    const __m128i v_bswap16_128 = _mm_setr_epi8(
        1, 0, 3, 2, 5, 4, 7, 6, 9, 8, 11, 10, 13, 12, 15, 14);
    const __m128i vs32_0 = _mm_cvtsi32_si128(static_cast<int>(bits[0] ? (32u - bits[0]) : 0u));
    const __m128i vs32_1 = _mm_cvtsi32_si128(static_cast<int>(bits[1] ? (32u - bits[0] - bits[1]) : 0u));
    const __m128i vs32_2 = _mm_cvtsi32_si128(static_cast<int>(bits[2] ? (32u - bits[0] - bits[1] - bits[2]) : 0u));
    const __m128i vs32_3 = _mm_cvtsi32_si128(static_cast<int>(bits[3] ? (32u - bits[0] - bits[1] - bits[2] - bits[3]) : 0u));
    const __m128i vs16_0 = _mm_cvtsi32_si128(static_cast<int>(bits[0] ? (16u - bits[0]) : 0u));
    const __m128i vs16_1 = _mm_cvtsi32_si128(static_cast<int>(bits[1] ? (16u - bits[0] - bits[1]) : 0u));
    const __m128i vs16_2 = _mm_cvtsi32_si128(static_cast<int>(bits[2] ? (16u - bits[0] - bits[1] - bits[2]) : 0u));
    const __m128i vs16_3 = _mm_cvtsi32_si128(static_cast<int>(bits[3] ? (16u - bits[0] - bits[1] - bits[2] - bits[3]) : 0u));
    const __m256i vm0 = _mm256_set1_epi32(static_cast<int32_t>(m0));
    const __m256i vm1 = _mm256_set1_epi32(static_cast<int32_t>(m1));
    const __m256i vm2 = _mm256_set1_epi32(static_cast<int32_t>(m2));
    const __m256i vm3 = _mm256_set1_epi32(static_cast<int32_t>(m3));

    uint32_t bp = 0;

    for (uint32_t v = 0; v < n; v += 8u) {
        __m256i r0, r1, r2, r3;
        const bool full8 = (v + 8u <= ctx.num_verts);
        const uint32_t byte0 = bp >> 3;

        if (stride_bits == 32u && full8 && byte0 + 32u <= avail_bytes) {
            const __m256i w = _mm256_shuffle_epi8(
                _mm256_loadu_si256(reinterpret_cast<const __m256i*>(src + byte0)), v_bswap32);
            r0 = _mm256_and_si256(_mm256_srl_epi32(w, vs32_0), vm0);
            r1 = _mm256_and_si256(_mm256_srl_epi32(w, vs32_1), vm1);
            r2 = _mm256_and_si256(_mm256_srl_epi32(w, vs32_2), vm2);
            r3 = _mm256_and_si256(_mm256_srl_epi32(w, vs32_3), vm3);
            bp += 256u;
        } else if (stride_bits == 16u && full8 && byte0 + 16u <= avail_bytes) {
            const __m128i w16 = _mm_shuffle_epi8(
                _mm_loadu_si128(reinterpret_cast<const __m128i*>(src + byte0)), v_bswap16_128);
            const __m256i w = _mm256_cvtepu16_epi32(w16);
            r0 = _mm256_and_si256(_mm256_srl_epi32(w, vs16_0), vm0);
            r1 = _mm256_and_si256(_mm256_srl_epi32(w, vs16_1), vm1);
            r2 = _mm256_and_si256(_mm256_srl_epi32(w, vs16_2), vm2);
            r3 = _mm256_and_si256(_mm256_srl_epi32(w, vs16_3), vm3);
            bp += 128u;
        } else if (fast_word && full8 && ((bp + 7u * stride_bits) >> 3) + 8u <= avail_bytes) {
            uint64_t w0 = rd_be64(src + (bp >> 3)) << (bp & 7u); bp += stride_bits;
            uint64_t w1 = rd_be64(src + (bp >> 3)) << (bp & 7u); bp += stride_bits;
            uint64_t w2 = rd_be64(src + (bp >> 3)) << (bp & 7u); bp += stride_bits;
            uint64_t w3 = rd_be64(src + (bp >> 3)) << (bp & 7u); bp += stride_bits;
            uint64_t w4 = rd_be64(src + (bp >> 3)) << (bp & 7u); bp += stride_bits;
            uint64_t w5 = rd_be64(src + (bp >> 3)) << (bp & 7u); bp += stride_bits;
            uint64_t w6 = rd_be64(src + (bp >> 3)) << (bp & 7u); bp += stride_bits;
            uint64_t w7 = rd_be64(src + (bp >> 3)) << (bp & 7u); bp += stride_bits;
            r0 = _mm256_setr_epi32(
                static_cast<int32_t>((w0 >> sh0) & m0), static_cast<int32_t>((w1 >> sh0) & m0),
                static_cast<int32_t>((w2 >> sh0) & m0), static_cast<int32_t>((w3 >> sh0) & m0),
                static_cast<int32_t>((w4 >> sh0) & m0), static_cast<int32_t>((w5 >> sh0) & m0),
                static_cast<int32_t>((w6 >> sh0) & m0), static_cast<int32_t>((w7 >> sh0) & m0));
            r1 = _mm256_setr_epi32(
                static_cast<int32_t>((w0 >> sh1) & m1), static_cast<int32_t>((w1 >> sh1) & m1),
                static_cast<int32_t>((w2 >> sh1) & m1), static_cast<int32_t>((w3 >> sh1) & m1),
                static_cast<int32_t>((w4 >> sh1) & m1), static_cast<int32_t>((w5 >> sh1) & m1),
                static_cast<int32_t>((w6 >> sh1) & m1), static_cast<int32_t>((w7 >> sh1) & m1));
            r2 = _mm256_setr_epi32(
                static_cast<int32_t>((w0 >> sh2) & m2), static_cast<int32_t>((w1 >> sh2) & m2),
                static_cast<int32_t>((w2 >> sh2) & m2), static_cast<int32_t>((w3 >> sh2) & m2),
                static_cast<int32_t>((w4 >> sh2) & m2), static_cast<int32_t>((w5 >> sh2) & m2),
                static_cast<int32_t>((w6 >> sh2) & m2), static_cast<int32_t>((w7 >> sh2) & m2));
            r3 = _mm256_setr_epi32(
                static_cast<int32_t>((w0 >> sh3) & m3), static_cast<int32_t>((w1 >> sh3) & m3),
                static_cast<int32_t>((w2 >> sh3) & m3), static_cast<int32_t>((w3 >> sh3) & m3),
                static_cast<int32_t>((w4 >> sh3) & m3), static_cast<int32_t>((w5 >> sh3) & m3),
                static_cast<int32_t>((w6 >> sh3) & m3), static_cast<int32_t>((w7 >> sh3) & m3));
        } else {
            alignas(32) uint32_t raw0[8]{};
            alignas(32) uint32_t raw1[8]{};
            alignas(32) uint32_t raw2[8]{};
            alignas(32) uint32_t raw3[8]{};
            const uint32_t count = full8 ? 8u : (ctx.num_verts > v ? ctx.num_verts - v : 0u);
            for (uint32_t lane = 0; lane < count; ++lane) {
                const uint32_t byte_pos = bp >> 3;
                if (fast_word && byte_pos + 8u <= avail_bytes) {
                    const uint64_t w = rd_be64(src + byte_pos) << (bp & 7u);
                    raw0[lane] = static_cast<uint32_t>((w >> sh0) & m0);
                    raw1[lane] = static_cast<uint32_t>((w >> sh1) & m1);
                    raw2[lane] = static_cast<uint32_t>((w >> sh2) & m2);
                    raw3[lane] = static_cast<uint32_t>((w >> sh3) & m3);
                } else {
                    uint32_t cbp = bp;
                    raw0[lane] = bits[0] ? read_be_bits_safe(src, avail_bytes, cbp, bits[0]) : 0u;
                    cbp += bits[0];
                    raw1[lane] = bits[1] ? read_be_bits_safe(src, avail_bytes, cbp, bits[1]) : 0u;
                    cbp += bits[1];
                    raw2[lane] = bits[2] ? read_be_bits_safe(src, avail_bytes, cbp, bits[2]) : 0u;
                    cbp += bits[2];
                    raw3[lane] = bits[3] ? read_be_bits_safe(src, avail_bytes, cbp, bits[3]) : 0u;
                }
                bp += stride_bits;
            }
            r0 = _mm256_load_si256(reinterpret_cast<const __m256i*>(raw0));
            r1 = _mm256_load_si256(reinterpret_cast<const __m256i*>(raw1));
            r2 = _mm256_load_si256(reinterpret_cast<const __m256i*>(raw2));
            r3 = _mm256_load_si256(reinterpret_cast<const __m256i*>(raw3));
        }

        const __m256i i0 = _mm256_add_epi32(_mm256_or_si256(v_base, _mm256_slli_epi32(r0, 2)), v_ib[0]);
        const __m256i i1 = _mm256_add_epi32(_mm256_or_si256(v_base, _mm256_slli_epi32(r1, 2)), v_ib[1]);
        const __m256i i2 = _mm256_add_epi32(_mm256_or_si256(v_base, _mm256_slli_epi32(r2, 2)), v_ib[2]);
        const __m256i i3 = _mm256_add_epi32(_mm256_or_si256(v_base, _mm256_slli_epi32(r3, 2)), v_ib[3]);

        const __m256 f0 = _mm256_fmadd_ps(_mm256_castsi256_ps(i0), v_sc[0], v_of[0]);
        const __m256 f1 = _mm256_fmadd_ps(_mm256_castsi256_ps(i1), v_sc[1], v_of[1]);
        const __m256 f2 = _mm256_fmadd_ps(_mm256_castsi256_ps(i2), v_sc[2], v_of[2]);
        const __m256 f3 = _mm256_fmadd_ps(_mm256_castsi256_ps(i3), v_sc[3], v_of[3]);

        store_soa4_to_aos(dst + v * 4u, f0, f1, f2, f3);
    }

    return true;
}

bool handle_op12(EdgeHleContext& ctx, EdgeWorkspace* ws, const EdgeJobInput* job, const uint8_t* cmd) noexcept {
    const uint8_t mode = static_cast<uint8_t>(cmd[1] & 0xFu);
    const uint16_t src_off = rd_be16(cmd + 2);
    const uint16_t num_tris = rd_be16(cmd + 4);
    const uint16_t extra_tris = rd_be16(cmd + 6);
    if (mode != 0u || extra_tris > num_tris || src_off > job->input_size) {
        return false;
    }
    const uint32_t tri_blocks = (num_tris + 7u) & ~7u;
    if (tri_blocks > 16384u) {
        return false;
    }
    ctx.num_idx_in = static_cast<uint32_t>(num_tris) * 3u;
    ctx.num_idx_out = ctx.num_idx_in;
    ctx.seam_idx = static_cast<uint32_t>(extra_tris) * 3u;

    const uint8_t* src = job->input_buf + src_off;
    const uint32_t avail_bytes = job->input_size - src_off;
    const __m256i shuf = _mm256_setr_epi8(
        1, 0, 3, 2, 5, 4, -1, -1, 7, 6, 9, 8, 11, 10, -1, -1,
        1, 0, 3, 2, 5, 4, -1, -1, 7, 6, 9, 8, 11, 10, -1, -1);
    uint32_t t = 0;
    while (t + 4u <= tri_blocks && t * 6u + 28u <= avail_bytes) {
        const __m128i lo = _mm_loadu_si128(reinterpret_cast<const __m128i*>(src + t * 6u));
        const __m128i hi = _mm_loadu_si128(reinterpret_cast<const __m128i*>(src + t * 6u + 12u));
        const __m256i v = _mm256_shuffle_epi8(_mm256_set_m128i(hi, lo), shuf);
        _mm256_storeu_si256(reinterpret_cast<__m256i*>(ws->indices + t * 4u), v);
        t += 4u;
    }
    for (; t < tri_blocks; ++t) {
        const uint32_t b = t * 6u;
        ws->indices[t * 4u + 0u] = (b + 2u <= avail_bytes) ? rd_be16(src + b + 0u) : 0u;
        ws->indices[t * 4u + 1u] = (b + 4u <= avail_bytes) ? rd_be16(src + b + 2u) : 0u;
        ws->indices[t * 4u + 2u] = (b + 6u <= avail_bytes) ? rd_be16(src + b + 4u) : 0u;
        ws->indices[t * 4u + 3u] = 0u;
    }
    return true;
}

bool handle_op14(EdgeHleContext& ctx, const EdgeJobInput* job, const uint8_t* cmd) noexcept {
    const uint16_t vp_off = rd_be16(cmd + 2);
    if (static_cast<uint32_t>(vp_off) + 0x60u > job->input_size) {
        return false;
    }
    const uint8_t* vp = job->input_buf + vp_off;
    ctx.cull_mode = vp[0];
    ctx.front_face = vp[1];
    ctx.no_clip = vp[2];
    ctx.s_left = rd_be16(vp + 8);
    ctx.s_right = rd_be16(vp + 10);
    ctx.s_top = rd_be16(vp + 12);
    ctx.s_bot = rd_be16(vp + 14);
    for (int i = 0; i < 16; ++i) {
        ctx.mvp[i] = rd_be_f32(vp + 16 + i * 4);
    }
    for (int i = 0; i < 4; ++i) {
        ctx.vpt[i] = rd_be_f32(vp + 0x50 + i * 4);
    }
    ctx.has_vp = true;
    return true;
}

bool handle_op15(EdgeHleContext& ctx, const EdgeJobInput* job, const uint8_t* cmd) noexcept {
    const uint16_t off = rd_be16(cmd + 2);
    if (static_cast<uint32_t>(off) + 64u > job->input_size) {
        return false;
    }
    for (int i = 0; i < 16; ++i) {
        ctx.local_mat[i] = rd_be_f32(job->input_buf + off + i * 4);
    }
    ctx.has_local_mat = true;
    return true;
}

bool handle_op19(EdgeHleContext& ctx, const EdgeJobInput* job, const uint8_t* cmd) noexcept {
    ctx.mat_off = rd_be16(cmd + 2);
    if (static_cast<uint32_t>(ctx.mat_off) + 4u <= job->input_size) {
        ctx.morph_weight = rd_be_f32(job->input_buf + ctx.mat_off);
    }
    return true;
}

bool handle_op20(EdgeHleContext& ctx, EdgeWorkspace* ws, const EdgeJobInput* job, const uint8_t* cmd) noexcept {
    const uint16_t src_off = rd_be16(cmd + 2);
    const uint16_t cnt = rd_be16(cmd + 4);
    if (cnt > EDGE_HLE_MAX_VERTS ||
        static_cast<uint32_t>(src_off) + static_cast<uint32_t>(cnt) * 2u > job->input_size) {
        return false;
    }
    const uint8_t* src = job->input_buf + src_off;
    for (uint16_t i = 0; i < cnt; ++i) {
        ws->morph_targets[i] = rd_be16(src + i * 2u);
    }
    ctx.has_morph_targets = true;
    ctx.morph_target_count = cnt;
    return true;
}

bool handle_op24(EdgeHleContext& ctx, EdgeWorkspace* ws, const EdgeJobInput* job, const uint8_t* cmd) noexcept {
    const uint16_t off0 = rd_be16(cmd + 2);
    const uint16_t sz0 = rd_be16(cmd + 4);
    const uint16_t off1 = rd_be16(cmd + 6);
    const uint16_t sz1 = rd_be16(cmd + 8);
    const uint16_t off2 = rd_be16(cmd + 10);
    const uint16_t sz2 = rd_be16(cmd + 12);
    const uint16_t off3 = rd_be16(cmd + 14);
    const uint16_t off3b = rd_be16(cmd + 16);
    const uint16_t sz3 = rd_be16(cmd + 18);

    if (off3b != 0u ||
        static_cast<uint32_t>(off0) + sz0 > job->input_size ||
        static_cast<uint32_t>(off1) + sz1 > job->input_size ||
        static_cast<uint32_t>(off2) + sz2 > job->input_size ||
        static_cast<uint32_t>(off3) + sz3 > job->input_size ||
        static_cast<uint32_t>(sz0) + 1u > EDGE_HLE_MAX_SKIN_STREAM_BYTES ||
        (sz1 >> 1) > EDGE_HLE_MAX_SKIN_STREAM_BYTES ||
        (sz2 >> 1) > EDGE_HLE_MAX_SKIN_STREAM_BYTES ||
        sz3 > EDGE_HLE_MAX_SKIN_S3_FLOATS) {
        return false;
    }

    if (sz0 > 0u) {
        std::memcpy(ws->skin_s0, job->input_buf + off0, sz0);
    }
    ws->skin_s0[sz0] = 0x08u; // sentinel
    ctx.skin_s0_len = static_cast<uint32_t>(sz0) + 1u;

    const uint32_t n1 = sz1 >> 1;
    const uint8_t* src1 = job->input_buf + off1;
    for (uint32_t i = 0; i < n1; ++i) {
        ws->skin_s1[i] = rd_be16(src1 + i * 2u);
    }
    ctx.skin_s1_cnt = n1;

    const uint32_t n2 = sz2 >> 1;
    const uint8_t* src2 = job->input_buf + off2;
    for (uint32_t i = 0; i < n2; ++i) {
        ws->skin_s2[i] = rd_be16(src2 + i * 2u);
    }
    ctx.skin_s2_cnt = n2;

    const uint8_t* src3 = job->input_buf + off3;
    const float w_scale = std::bit_cast<float>(0x3B808081u);
    const __m256 v_wscale = _mm256_set1_ps(w_scale);
    uint32_t k = 0;
    for (; k + 8u <= sz3; k += 8u) {
        const __m128i u8v = _mm_loadl_epi64(reinterpret_cast<const __m128i*>(src3 + k));
        const __m256i i32v = _mm256_cvtepu8_epi32(u8v);
        const __m256 fv = _mm256_mul_ps(_mm256_cvtepi32_ps(i32v), v_wscale);
        _mm256_storeu_ps(ws->skin_s3 + k, fv);
    }
    for (; k < sz3; ++k) {
        ws->skin_s3[k] = static_cast<float>(src3[k]) * w_scale;
    }
    ctx.skin_s3_cnt = sz3;
    ctx.has_skin_streams = true;
    return true;
}

void convert_skin_mats_to_dq(float* mats, uint32_t num_mats) noexcept {
    const auto rsqrt1 = [](float x) noexcept -> float {
        if (x <= 0.0f) {
            return 0.0f;
        }
        const __m128 s = _mm_set_ss(x);
        return _mm_cvtss_f32(sse_rsqrt_1nr(s));
    };

    for (uint32_t m = 0; m < num_mats; ++m) {
        float* mp = mats + m * 12u;
        const float r0[4] = {mp[0], mp[1], mp[2],  mp[3]};
        const float r1[4] = {mp[4], mp[5], mp[6],  mp[7]};
        const float r2[4] = {mp[8], mp[9], mp[10], mp[11]};

        const float l2_0 = std::fmaf(r0[0], r0[0], std::fmaf(r0[1], r0[1], r0[2] * r0[2]));
        const float l2_1 = std::fmaf(r1[0], r1[0], std::fmaf(r1[1], r1[1], r1[2] * r1[2]));
        const float l2_2 = std::fmaf(r2[0], r2[0], std::fmaf(r2[1], r2[1], r2[2] * r2[2]));
        const float i0 = rsqrt1(l2_0);
        const float i1 = rsqrt1(l2_1);
        const float i2 = rsqrt1(l2_2);
        const float sx = l2_0 * i0;
        const float sy = l2_1 * i1;
        const float sz = l2_2 * i2;

        const float m00 = r0[0] * i0, m01 = r0[1] * i0, m02 = r0[2] * i0, tx = r0[3] * i0;
        const float m10 = r1[0] * i1, m11 = r1[1] * i1, m12 = r1[2] * i1, ty = r1[3] * i1;
        const float m20 = r2[0] * i2, m21 = r2[1] * i2, m22 = r2[2] * i2, tz = r2[3] * i2;

        const bool tr_neg = (m00 + m11 + m22) < 0.0f;
        const bool c36 = (m00 > m11) && (m00 > m22);
        const bool c38 = (m11 > m22);

        const float f40 = (tr_neg && !c36) ? -1.0f : 1.0f;
        const float f37 = (tr_neg && (c36 || !c38)) ? -1.0f : 1.0f;
        const float f39 = (tr_neg && (c36 || c38)) ? -1.0f : 1.0f;

        const float q0 = m21 - f40 * m12;
        const float q1 = m02 - f37 * m20;
        const float q2 = m10 - f39 * m01;
        const float q3 = 1.0f + f40 * m00 + f37 * m11 + f39 * m22;
        const float qlen2 = q0 * q0 + q1 * q1 + q2 * q2 + q3 * q3;
        const float invn = rsqrt1(qlen2);
        const float qv[4] = {q0 * invn, q1 * invn, q2 * invn, q3 * invn};

        const uint32_t idx = (tr_neg ? 4u : 0u) | (c36 ? 2u : 0u) | (c38 ? 1u : 0u);
        static constexpr uint8_t kPerm[8][4] = {
            {0, 1, 2, 3}, {0, 1, 2, 3}, {0, 1, 2, 3}, {0, 1, 2, 3},
            {1, 0, 3, 2}, {2, 3, 0, 1}, {3, 2, 1, 0}, {3, 2, 1, 0},
        };
        const float qx = qv[kPerm[idx][0]];
        const float qy = qv[kPerm[idx][1]];
        const float qz = qv[kPerm[idx][2]];
        const float qw = qv[kPerm[idx][3]];

        const float hx = -0.5f * tx;
        const float hy = -0.5f * ty;
        const float hz = -0.5f * tz;
        const float qd_x = qy * hz - hx * qw - qz * hy;
        const float qd_y = qz * hx - qw * hy - qx * hz;
        const float qd_z = qx * hy - hz * qw - hx * qy;
        const float qd_w = qx * hx + qy * hy + qz * hz;

        mp[0]  = qx;   mp[1]  = qy;   mp[2]  = qz;   mp[3]  = qw;
        mp[4]  = qd_x; mp[5]  = qd_y; mp[6]  = qd_z; mp[7]  = qd_w;
        mp[8]  = sx;   mp[9]  = sy;   mp[10] = sz;   mp[11] = 1.0f;
    }
}

bool handle_op25(EdgeHleContext& ctx, EdgeWorkspace* ws, const EdgeJobInput* job, const uint8_t* cmd) noexcept {
    const uint8_t flags = cmd[1];
    const uint16_t src_off = rd_be16(cmd + 2);
    const uint16_t num_mats = rd_be16(cmd + 4);
    const bool is_3x4 = (flags & 0x0Fu) != 0u;
    const bool is_dq = (flags & 0x10u) != 0u;
    const uint32_t stride_in = is_3x4 ? 48u : 64u;
    if (num_mats > EDGE_HLE_MAX_SKIN_MATS ||
        static_cast<uint32_t>(src_off) + static_cast<uint32_t>(num_mats) * stride_in > job->input_size) {
        ctx.err_info = num_mats;
        return false;
    }
    const uint8_t* src = job->input_buf + src_off;
    if (!is_3x4) {
        for (uint32_t m = 0; m < num_mats; ++m) {
            const uint8_t* mp = src + m * 64u;
            float* dst = ws->skin_mats + m * 12u;
            for (uint32_t r = 0; r < 3u; ++r) {
                dst[r * 4u + 0u] = rd_be_f32(mp + 0u  + r * 4u);
                dst[r * 4u + 1u] = rd_be_f32(mp + 16u + r * 4u);
                dst[r * 4u + 2u] = rd_be_f32(mp + 32u + r * 4u);
                dst[r * 4u + 3u] = rd_be_f32(mp + 48u + r * 4u);
            }
        }
    } else {
        for (uint32_t m = 0; m < num_mats; ++m) {
            const uint8_t* mp = src + m * 48u;
            float* dst = ws->skin_mats + m * 12u;
            for (uint32_t j = 0; j < 12u; ++j) {
                dst[j] = rd_be_f32(mp + j * 4u);
            }
        }
    }
    if (is_dq) {
        convert_skin_mats_to_dq(ws->skin_mats, num_mats);
    }
    ctx.skin_mat_count = num_mats;
    ctx.skin_is_dq = is_dq;
    return true;
}

bool handle_op33_dqs(EdgeHleContext& ctx, EdgeWorkspace* ws, uint8_t mode) noexcept {
    if (!ctx.skin_is_dq || (mode != 1u && mode != 7u)) {
        ctx.err_info = mode;
        return false;
    }
    float* pos_tbl = find_mutable_uniform_table(ctx, 1u);
    float* norm_tbl = (mode == 7u) ? find_mutable_uniform_table(ctx, 2u) : nullptr;
    float* tan_tbl = (mode == 7u) ? find_mutable_uniform_table(ctx, 3u) : nullptr;
    if (!pos_tbl || (mode == 7u && (!norm_tbl || !tan_tbl))) {
        ctx.err_info = mode;
        return false;
    }

    const uint32_t max_v_aligned = (ctx.num_verts + 3u) & ~3u;
    const __m128 v_sign = _mm_castsi128_ps(_mm_set1_epi32(static_cast<int>(0x80000000u)));
    const __m128 v_two = _mm_set1_ps(2.0f);
    __m128 qr[4]{}, qd[4]{}, sc[4]{};

    uint32_t p0 = 0, p1 = 0, p2 = 0, p3 = 0, v = 0;
    while (p0 < ctx.skin_s0_len) {
        const uint8_t b = ws->skin_s0[p0++];
        if (b == 0x08u) {
            break;
        }
        switch (b) {
        case 0x00u:
            break;
        case 0x02u: {
            if (p2 + 4u > ctx.skin_s2_cnt) {
                ctx.err_info = 0x02u;
                return false;
            }
            const uint16_t lane[4] = {
                ws->skin_s2[p2 + 1u], ws->skin_s2[p2 + 0u],
                ws->skin_s2[p2 + 3u], ws->skin_s2[p2 + 2u],
            };
            p2 += 4u;
            for (int k = 0; k < 4; ++k) {
                const uint32_t mi = static_cast<uint32_t>(lane[k] & ~7u) / 48u;
                if (mi >= ctx.skin_mat_count) {
                    ctx.err_info = static_cast<uint16_t>(mi);
                    return false;
                }
                const float* mp = ws->skin_mats + mi * 12u;
                qr[k] = _mm_loadu_ps(mp + 0);
                qd[k] = _mm_loadu_ps(mp + 4);
                sc[k] = _mm_loadu_ps(mp + 8);
            }
            break;
        }
        case 0x04u: {
            if (p1 + 1u > ctx.skin_s1_cnt) {
                ctx.err_info = 0x04u;
                return false;
            }
            const uint32_t mi = static_cast<uint32_t>(ws->skin_s1[p1++] & ~7u) / 48u;
            if (mi >= ctx.skin_mat_count) {
                ctx.err_info = static_cast<uint16_t>(mi);
                return false;
            }
            const float* mp = ws->skin_mats + mi * 12u;
            const __m128 r = _mm_loadu_ps(mp + 0);
            const __m128 d = _mm_loadu_ps(mp + 4);
            const __m128 s = _mm_loadu_ps(mp + 8);
            for (int k = 0; k < 4; ++k) {
                qr[k] = r;
                qd[k] = d;
                sc[k] = s;
            }
            break;
        }
        case 0x06u: {
            const uint32_t p1_start = p1;
            const uint32_t p3_start = p3;
            __m128 max_w = _mm_setzero_ps();
            __m128 q_pivot[4]{};
            bool first = true;
            for (;;) {
                if (p1 + 1u > ctx.skin_s1_cnt || p3 + 4u > ctx.skin_s3_cnt) {
                    ctx.err_info = 0x06u;
                    return false;
                }
                const uint16_t entry = ws->skin_s1[p1++];
                const uint32_t mi = static_cast<uint32_t>(entry & ~7u) / 48u;
                if (mi >= ctx.skin_mat_count) {
                    ctx.err_info = static_cast<uint16_t>(mi);
                    return false;
                }
                const __m128 b_qr = _mm_loadu_ps(ws->skin_mats + mi * 12u);
                const __m128 vw = _mm_loadu_ps(ws->skin_s3 + p3);
                p3 += 4u;
                if (first) {
                    max_w = vw;
                    for (int k = 0; k < 4; ++k) {
                        q_pivot[k] = b_qr;
                    }
                    first = false;
                } else {
                    alignas(16) float w_arr[4], m_arr[4];
                    _mm_store_ps(w_arr, vw);
                    _mm_store_ps(m_arr, max_w);
                    for (int k = 0; k < 4; ++k) {
                        if (w_arr[k] > m_arr[k]) {
                            m_arr[k] = w_arr[k];
                            q_pivot[k] = b_qr;
                        }
                    }
                    max_w = _mm_load_ps(m_arr);
                }
                if ((entry & 4u) == 0u) {
                    break;
                }
            }

            p1 = p1_start;
            p3 = p3_start;
            for (int k = 0; k < 4; ++k) {
                qr[k] = _mm_setzero_ps();
                qd[k] = _mm_setzero_ps();
                sc[k] = _mm_setzero_ps();
            }
            for (;;) {
                const uint16_t entry = ws->skin_s1[p1++];
                const uint32_t mi = static_cast<uint32_t>(entry & ~7u) / 48u;
                const float* mp = ws->skin_mats + mi * 12u;
                const __m128 b_qr = _mm_loadu_ps(mp + 0);
                const __m128 b_qd = _mm_loadu_ps(mp + 4);
                const __m128 b_sc = _mm_loadu_ps(mp + 8);
                const __m128 vw = _mm_loadu_ps(ws->skin_s3 + p3);
                p3 += 4u;
                const __m128 warr[4] = {
                    _mm_permute_ps(vw, _MM_SHUFFLE(0, 0, 0, 0)),
                    _mm_permute_ps(vw, _MM_SHUFFLE(1, 1, 1, 1)),
                    _mm_permute_ps(vw, _MM_SHUFFLE(2, 2, 2, 2)),
                    _mm_permute_ps(vw, _MM_SHUFFLE(3, 3, 3, 3)),
                };
                for (int k = 0; k < 4; ++k) {
                    const __m128 dp = _mm_dp_ps(q_pivot[k], b_qr, 0xFF);
                    const __m128 wk_signed = _mm_xor_ps(warr[k], _mm_and_ps(dp, v_sign));
                    qr[k] = _mm_fmadd_ps(b_qr, wk_signed, qr[k]);
                    qd[k] = _mm_fmadd_ps(b_qd, wk_signed, qd[k]);
                    sc[k] = _mm_fmadd_ps(b_sc, warr[k], sc[k]);
                }
                if ((entry & 4u) == 0u) {
                    break;
                }
            }
            break;
        }
        case 0x0Au: {
            const uint32_t p2_start = p2;
            const uint32_t p3_start = p3;
            __m128 max_w = _mm_setzero_ps();
            __m128 q_pivot[4]{};
            bool first = true;
            for (;;) {
                if (p2 + 4u > ctx.skin_s2_cnt || p3 + 4u > ctx.skin_s3_cnt) {
                    ctx.err_info = 0x0Au;
                    return false;
                }
                const uint16_t lane[4] = {
                    ws->skin_s2[p2 + 1u], ws->skin_s2[p2 + 0u],
                    ws->skin_s2[p2 + 3u], ws->skin_s2[p2 + 2u],
                };
                p2 += 4u;
                const __m128 vw = _mm_loadu_ps(ws->skin_s3 + p3);
                p3 += 4u;
                alignas(16) float w_arr[4], m_arr[4];
                _mm_store_ps(w_arr, vw);
                if (first) {
                    max_w = vw;
                    for (int k = 0; k < 4; ++k) {
                        const uint32_t mi = static_cast<uint32_t>(lane[k] & ~7u) / 48u;
                        if (mi >= ctx.skin_mat_count) {
                            ctx.err_info = static_cast<uint16_t>(mi);
                            return false;
                        }
                        q_pivot[k] = _mm_loadu_ps(ws->skin_mats + mi * 12u);
                    }
                    first = false;
                } else {
                    _mm_store_ps(m_arr, max_w);
                    for (int k = 0; k < 4; ++k) {
                        const uint32_t mi = static_cast<uint32_t>(lane[k] & ~7u) / 48u;
                        if (mi >= ctx.skin_mat_count) {
                            ctx.err_info = static_cast<uint16_t>(mi);
                            return false;
                        }
                        if (w_arr[k] > m_arr[k]) {
                            m_arr[k] = w_arr[k];
                            q_pivot[k] = _mm_loadu_ps(ws->skin_mats + mi * 12u);
                        }
                    }
                    max_w = _mm_load_ps(m_arr);
                }
                if ((lane[2] & 4u) == 0u) {
                    break;
                }
            }

            p2 = p2_start;
            p3 = p3_start;
            for (int k = 0; k < 4; ++k) {
                qr[k] = _mm_setzero_ps();
                qd[k] = _mm_setzero_ps();
                sc[k] = _mm_setzero_ps();
            }
            for (;;) {
                const uint16_t lane[4] = {
                    ws->skin_s2[p2 + 1u], ws->skin_s2[p2 + 0u],
                    ws->skin_s2[p2 + 3u], ws->skin_s2[p2 + 2u],
                };
                p2 += 4u;
                const __m128 vw = _mm_loadu_ps(ws->skin_s3 + p3);
                p3 += 4u;
                const __m128 warr[4] = {
                    _mm_permute_ps(vw, _MM_SHUFFLE(0, 0, 0, 0)),
                    _mm_permute_ps(vw, _MM_SHUFFLE(1, 1, 1, 1)),
                    _mm_permute_ps(vw, _MM_SHUFFLE(2, 2, 2, 2)),
                    _mm_permute_ps(vw, _MM_SHUFFLE(3, 3, 3, 3)),
                };
                for (int k = 0; k < 4; ++k) {
                    const uint32_t mi = static_cast<uint32_t>(lane[k] & ~7u) / 48u;
                    const float* mp = ws->skin_mats + mi * 12u;
                    const __m128 b_qr = _mm_loadu_ps(mp + 0);
                    const __m128 b_qd = _mm_loadu_ps(mp + 4);
                    const __m128 b_sc = _mm_loadu_ps(mp + 8);
                    const __m128 dp = _mm_dp_ps(q_pivot[k], b_qr, 0xFF);
                    const __m128 wk_signed = _mm_xor_ps(warr[k], _mm_and_ps(dp, v_sign));
                    qr[k] = _mm_fmadd_ps(b_qr, wk_signed, qr[k]);
                    qd[k] = _mm_fmadd_ps(b_qd, wk_signed, qd[k]);
                    sc[k] = _mm_fmadd_ps(b_sc, warr[k], sc[k]);
                }
                if ((lane[2] & 4u) == 0u) {
                    break;
                }
            }
            break;
        }
        default:
            ctx.err_info = b;
            return false;
        }

        if (v < max_v_aligned) {
            __m128 qx = qr[0], qy = qr[1], qz = qr[2], qw = qr[3];
            __m128 dx = qd[0], dy = qd[1], dz = qd[2], dw = qd[3];
            _MM_TRANSPOSE4_PS(qx, qy, qz, qw);
            _MM_TRANSPOSE4_PS(dx, dy, dz, dw);

            const __m128 len2 = _mm_fmadd_ps(qw, qw, _mm_fmadd_ps(qz, qz, _mm_fmadd_ps(qy, qy, _mm_mul_ps(qx, qx))));
            const __m128 inv = sse_rsqrt_1nr(len2);
            qx = _mm_mul_ps(qx, inv);
            qy = _mm_mul_ps(qy, inv);
            qz = _mm_mul_ps(qz, inv);
            qw = _mm_mul_ps(qw, inv);
            dx = _mm_mul_ps(dx, inv);
            dy = _mm_mul_ps(dy, inv);
            dz = _mm_mul_ps(dz, inv);
            dw = _mm_mul_ps(dw, inv);

            const __m128 dot_rd = _mm_fmadd_ps(qw, dw, _mm_fmadd_ps(qz, dz, _mm_fmadd_ps(qy, dy, _mm_mul_ps(qx, dx))));
            dx = _mm_fnmadd_ps(dot_rd, qx, dx);
            dy = _mm_fnmadd_ps(dot_rd, qy, dy);
            dz = _mm_fnmadd_ps(dot_rd, qz, dz);
            dw = _mm_fnmadd_ps(dot_rd, qw, dw);

            const __m128 p_orig0 = _mm_loadu_ps(pos_tbl + (v + 0u) * 4u);
            const __m128 p_orig1 = _mm_loadu_ps(pos_tbl + (v + 1u) * 4u);
            const __m128 p_orig2 = _mm_loadu_ps(pos_tbl + (v + 2u) * 4u);
            const __m128 p_orig3 = _mm_loadu_ps(pos_tbl + (v + 3u) * 4u);
            __m128 px = p_orig0, py = p_orig1, pz = p_orig2, pw = p_orig3;
            _MM_TRANSPOSE4_PS(px, py, pz, pw);

            const __m128 ux = _mm_fmadd_ps(qw, px, _mm_add_ps(dx, _mm_fmsub_ps(qy, pz, _mm_mul_ps(qz, py))));
            const __m128 uy = _mm_fmadd_ps(qw, py, _mm_add_ps(dy, _mm_fmsub_ps(qz, px, _mm_mul_ps(qx, pz))));
            const __m128 uz = _mm_fmadd_ps(qw, pz, _mm_add_ps(dz, _mm_fmsub_ps(qx, py, _mm_mul_ps(qy, px))));

            const __m128 vx = _mm_add_ps(_mm_fmsub_ps(qw, dx, _mm_mul_ps(qx, dw)), _mm_fmsub_ps(qy, uz, _mm_mul_ps(qz, uy)));
            const __m128 vy = _mm_add_ps(_mm_fmsub_ps(qw, dy, _mm_mul_ps(qy, dw)), _mm_fmsub_ps(qz, ux, _mm_mul_ps(qx, uz)));
            const __m128 vz = _mm_add_ps(_mm_fmsub_ps(qw, dz, _mm_mul_ps(qz, dw)), _mm_fmsub_ps(qx, uy, _mm_mul_ps(qy, ux)));

            __m128 ox = _mm_fmadd_ps(v_two, vx, px);
            __m128 oy = _mm_fmadd_ps(v_two, vy, py);
            __m128 oz = _mm_fmadd_ps(v_two, vz, pz);
            _MM_TRANSPOSE4_PS(ox, oy, oz, pw);
            ox = _mm_blend_ps(_mm_mul_ps(ox, sc[0]), p_orig0, 0x8);
            oy = _mm_blend_ps(_mm_mul_ps(oy, sc[1]), p_orig1, 0x8);
            oz = _mm_blend_ps(_mm_mul_ps(oz, sc[2]), p_orig2, 0x8);
            pw = _mm_blend_ps(_mm_mul_ps(pw, sc[3]), p_orig3, 0x8);
            _mm_storeu_ps(pos_tbl + (v + 0u) * 4u, ox);
            _mm_storeu_ps(pos_tbl + (v + 1u) * 4u, oy);
            _mm_storeu_ps(pos_tbl + (v + 2u) * 4u, oz);
            _mm_storeu_ps(pos_tbl + (v + 3u) * 4u, pw);

            if (mode == 7u) {
                const __m128 inv_sc[4] = {
                    sse_frest_fi(sc[0]), sse_frest_fi(sc[1]), sse_frest_fi(sc[2]), sse_frest_fi(sc[3]),
                };
                dqs_rotate_dir4(norm_tbl, v, qx, qy, qz, qw, inv_sc);
                dqs_rotate_dir4(tan_tbl, v, qx, qy, qz, qw, sc);
            }
        }
        v += 4u;
    }
    return true;
}

bool handle_op33(EdgeHleContext& ctx, EdgeWorkspace* ws, const uint8_t* cmd) noexcept {
    const uint8_t flags = cmd[1];
    if (!ctx.has_skin_streams) {
        ctx.err_info = 1u;
        return false;
    }
    const uint8_t mode = static_cast<uint8_t>(flags & 7u);
    if ((flags & 0x10u) != 0u) {
        return handle_op33_dqs(ctx, ws, mode);
    }
    if (ctx.skin_is_dq) {
        ctx.err_info = 2u;
        return false;
    }
    float* pos_tbl = find_mutable_uniform_table(ctx, 1u);
    float* norm_tbl = (mode >= 3u) ? find_mutable_uniform_table(ctx, 2u) : nullptr;
    float* tan_tbl = (mode >= 7u) ? find_mutable_uniform_table(ctx, 3u) : nullptr;
    if (!pos_tbl) {
        ctx.err_info = 3u;
        return false;
    }

    const uint32_t max_v_aligned = (ctx.num_verts + 3u) & ~3u;
    __m128 vr0[4]{}, vr1[4]{}, vr2[4]{};

    uint32_t p0 = 0, p1 = 0, p2 = 0, p3 = 0, v = 0;
    while (p0 < ctx.skin_s0_len) {
        const uint8_t b = ws->skin_s0[p0++];
        if (b == 0x08u) {
            break;
        }
        switch (b) {
        case 0x00u:
            break;
        case 0x02u: {
            if (p2 + 4u > ctx.skin_s2_cnt) {
                return false;
            }
            const uint16_t lane[4] = {
                ws->skin_s2[p2 + 1u], ws->skin_s2[p2 + 0u],
                ws->skin_s2[p2 + 3u], ws->skin_s2[p2 + 2u],
            };
            p2 += 4u;
            for (int k = 0; k < 4; ++k) {
                const uint32_t mi = static_cast<uint32_t>(lane[k] & ~7u) / 48u;
                if (mi >= ctx.skin_mat_count) {
                    return false;
                }
                const float* mp = ws->skin_mats + mi * 12u;
                vr0[k] = _mm_loadu_ps(mp + 0);
                vr1[k] = _mm_loadu_ps(mp + 4);
                vr2[k] = _mm_loadu_ps(mp + 8);
            }
            break;
        }
        case 0x04u: {
            if (p1 + 1u > ctx.skin_s1_cnt) {
                return false;
            }
            const uint32_t mi = static_cast<uint32_t>(ws->skin_s1[p1++] & ~7u) / 48u;
            if (mi >= ctx.skin_mat_count) {
                return false;
            }
            const float* mp = ws->skin_mats + mi * 12u;
            const __m128 r0 = _mm_loadu_ps(mp + 0);
            const __m128 r1 = _mm_loadu_ps(mp + 4);
            const __m128 r2 = _mm_loadu_ps(mp + 8);
            for (int k = 0; k < 4; ++k) {
                vr0[k] = r0;
                vr1[k] = r1;
                vr2[k] = r2;
            }
            break;
        }
        case 0x06u: {
            bool first = true;
            for (;;) {
                if (p1 + 1u > ctx.skin_s1_cnt || p3 + 4u > ctx.skin_s3_cnt) {
                    return false;
                }
                const uint16_t entry = ws->skin_s1[p1++];
                const uint32_t mi = static_cast<uint32_t>(entry & ~7u) / 48u;
                if (mi >= ctx.skin_mat_count) {
                    return false;
                }
                const float* mp = ws->skin_mats + mi * 12u;
                const __m128 r0 = _mm_loadu_ps(mp + 0);
                const __m128 r1 = _mm_loadu_ps(mp + 4);
                const __m128 r2 = _mm_loadu_ps(mp + 8);
                const __m128 vw = _mm_loadu_ps(ws->skin_s3 + p3);
                p3 += 4u;
                const __m128 wk0 = _mm_permute_ps(vw, _MM_SHUFFLE(0, 0, 0, 0));
                const __m128 wk1 = _mm_permute_ps(vw, _MM_SHUFFLE(1, 1, 1, 1));
                const __m128 wk2 = _mm_permute_ps(vw, _MM_SHUFFLE(2, 2, 2, 2));
                const __m128 wk3 = _mm_permute_ps(vw, _MM_SHUFFLE(3, 3, 3, 3));
                const __m128 warr[4] = {wk0, wk1, wk2, wk3};
                if (first) {
                    for (int k = 0; k < 4; ++k) {
                        vr0[k] = _mm_mul_ps(r0, warr[k]);
                        vr1[k] = _mm_mul_ps(r1, warr[k]);
                        vr2[k] = _mm_mul_ps(r2, warr[k]);
                    }
                    first = false;
                } else {
                    for (int k = 0; k < 4; ++k) {
                        vr0[k] = _mm_fmadd_ps(r0, warr[k], vr0[k]);
                        vr1[k] = _mm_fmadd_ps(r1, warr[k], vr1[k]);
                        vr2[k] = _mm_fmadd_ps(r2, warr[k], vr2[k]);
                    }
                }
                if ((entry & 4u) == 0u) {
                    break;
                }
            }
            break;
        }
        case 0x0Au: {
            bool first = true;
            for (;;) {
                if (p2 + 4u > ctx.skin_s2_cnt || p3 + 4u > ctx.skin_s3_cnt) {
                    return false;
                }
                const uint16_t lane[4] = {
                    ws->skin_s2[p2 + 1u], ws->skin_s2[p2 + 0u],
                    ws->skin_s2[p2 + 3u], ws->skin_s2[p2 + 2u],
                };
                p2 += 4u;
                const __m128 vw = _mm_loadu_ps(ws->skin_s3 + p3);
                p3 += 4u;
                const __m128 wk0 = _mm_permute_ps(vw, _MM_SHUFFLE(0, 0, 0, 0));
                const __m128 wk1 = _mm_permute_ps(vw, _MM_SHUFFLE(1, 1, 1, 1));
                const __m128 wk2 = _mm_permute_ps(vw, _MM_SHUFFLE(2, 2, 2, 2));
                const __m128 wk3 = _mm_permute_ps(vw, _MM_SHUFFLE(3, 3, 3, 3));
                const __m128 warr[4] = {wk0, wk1, wk2, wk3};
                for (int k = 0; k < 4; ++k) {
                    const uint32_t mi = static_cast<uint32_t>(lane[k] & ~7u) / 48u;
                    if (mi >= ctx.skin_mat_count) {
                        return false;
                    }
                    const float* mp = ws->skin_mats + mi * 12u;
                    const __m128 r0 = _mm_loadu_ps(mp + 0);
                    const __m128 r1 = _mm_loadu_ps(mp + 4);
                    const __m128 r2 = _mm_loadu_ps(mp + 8);
                    if (first) {
                        vr0[k] = _mm_mul_ps(r0, warr[k]);
                        vr1[k] = _mm_mul_ps(r1, warr[k]);
                        vr2[k] = _mm_mul_ps(r2, warr[k]);
                    } else {
                        vr0[k] = _mm_fmadd_ps(r0, warr[k], vr0[k]);
                        vr1[k] = _mm_fmadd_ps(r1, warr[k], vr1[k]);
                        vr2[k] = _mm_fmadd_ps(r2, warr[k], vr2[k]);
                    }
                }
                first = false;
                if ((lane[2] & 4u) == 0u) {
                    break;
                }
            }
            break;
        }
        default:
            return false;
        }

        if (v < max_v_aligned) {
            __m128 m00 = vr0[0], m01 = vr0[1], m02 = vr0[2], m03 = vr0[3];
            __m128 m10 = vr1[0], m11 = vr1[1], m12 = vr1[2], m13 = vr1[3];
            __m128 m20 = vr2[0], m21 = vr2[1], m22 = vr2[2], m23 = vr2[3];
            _MM_TRANSPOSE4_PS(m00, m01, m02, m03);
            _MM_TRANSPOSE4_PS(m10, m11, m12, m13);
            _MM_TRANSPOSE4_PS(m20, m21, m22, m23);

            __m128 px = _mm_loadu_ps(pos_tbl + (v + 0u) * 4u);
            __m128 py = _mm_loadu_ps(pos_tbl + (v + 1u) * 4u);
            __m128 pz = _mm_loadu_ps(pos_tbl + (v + 2u) * 4u);
            __m128 pw = _mm_loadu_ps(pos_tbl + (v + 3u) * 4u);
            _MM_TRANSPOSE4_PS(px, py, pz, pw);

            __m128 ox = _mm_fmadd_ps(py, m01, _mm_fmadd_ps(pz, m02, _mm_fmadd_ps(px, m00, m03)));
            __m128 oy = _mm_fmadd_ps(py, m11, _mm_fmadd_ps(pz, m12, _mm_fmadd_ps(px, m10, m13)));
            __m128 oz = _mm_fmadd_ps(py, m21, _mm_fmadd_ps(pz, m22, _mm_fmadd_ps(px, m20, m23)));
            _MM_TRANSPOSE4_PS(ox, oy, oz, pw);
            _mm_storeu_ps(pos_tbl + (v + 0u) * 4u, ox);
            _mm_storeu_ps(pos_tbl + (v + 1u) * 4u, oy);
            _mm_storeu_ps(pos_tbl + (v + 2u) * 4u, oz);
            _mm_storeu_ps(pos_tbl + (v + 3u) * 4u, pw);

            if (norm_tbl) {
                const __m128 c00 = _mm_fmsub_ps(m11, m22, _mm_mul_ps(m12, m21));
                const __m128 c01 = _mm_fmsub_ps(m12, m20, _mm_mul_ps(m10, m22));
                const __m128 c02 = _mm_fmsub_ps(m10, m21, _mm_mul_ps(m11, m20));
                const __m128 c10 = _mm_fmsub_ps(m21, m02, _mm_mul_ps(m22, m01));
                const __m128 c11 = _mm_fmsub_ps(m22, m00, _mm_mul_ps(m20, m02));
                const __m128 c12 = _mm_fmsub_ps(m20, m01, _mm_mul_ps(m21, m00));
                const __m128 c20 = _mm_fmsub_ps(m01, m12, _mm_mul_ps(m02, m11));
                const __m128 c21 = _mm_fmsub_ps(m02, m10, _mm_mul_ps(m00, m12));
                const __m128 c22 = _mm_fmsub_ps(m00, m11, _mm_mul_ps(m01, m10));
                skin_transform_dir4(norm_tbl, v, c00, c01, c02, c10, c11, c12, c20, c21, c22);
            }
            if (tan_tbl) {
                skin_transform_dir4(tan_tbl, v, m00, m01, m02, m10, m11, m12, m20, m21, m22);
            }
        }
        v += 4u;
    }
    return true;
}

bool handle_op26(EdgeHleContext& ctx, EdgeWorkspace* ws, const EdgeJobInput* job,
                 const EdgeHostOps* ops, const uint8_t* cmd, bool in_blend) noexcept {
    if (!ops->read_dma_list) {
        return false;
    }
    const uint16_t list_off = rd_be16(cmd + 2);
    const uint16_t list_sz = rd_be16(cmd + 4);
    const uint16_t dst_off = rd_be16(cmd + 6);

    const uint8_t* list_src = in_blend ? ws->blend_buf : job->input_buf;
    const uint32_t list_lim = in_blend ? EDGE_HLE_BLEND_BUF_SIZE : job->input_size;
    if ((list_sz & 7u) != 0u || static_cast<uint32_t>(list_off) + list_sz > list_lim) {
        ctx.err_info = list_off;
        return false;
    }

    const uint32_t count = list_sz >> 3;
    if (count > 256u) {
        ctx.err_info = static_cast<uint16_t>(count);
        return false;
    }

    EdgeDmaListEntry entries[256];
    uint32_t valid_count = 0u;
    uint32_t total_bytes = 0u;
    for (uint32_t i = 0; i < count; ++i) {
        const uint32_t ctrl_sz = rd_be32(list_src + list_off + i * 8u);
        const uint32_t ea = rd_be32(list_src + list_off + i * 8u + 4u);
        const uint32_t sz = ctrl_sz & 0xFFFFu;
        if (sz > 16384u) {
            ctx.err_info = static_cast<uint16_t>(sz);
            return false;
        }
        if (sz == 0u) {
            continue;
        }
        entries[valid_count++] = EdgeDmaListEntry{sz, ea};
        total_bytes += sz;
    }

    if (static_cast<uint32_t>(dst_off) + total_bytes > EDGE_HLE_BLEND_BUF_SIZE) {
        ctx.err_info = dst_off;
        return false;
    }

    ensure_blend_buf(ctx, ws, job);

    if (valid_count > 0u) {
        if (!ops->read_dma_list(ops->user, entries, valid_count, ws->blend_buf + dst_off)) {
            ctx.err_info = dst_off;
            return false;
        }
    }
    return true;
}

bool handle_op27(EdgeHleContext& ctx, EdgeWorkspace* ws, const EdgeJobInput* job, const uint8_t* cmd) noexcept {
    const uint16_t src_off = rd_be16(cmd + 2);
    const uint16_t num_runs = rd_be16(cmd + 4);
    const uint8_t* src = ctx.has_blend_buf ? ws->blend_buf : job->input_buf;
    const uint32_t src_lim = ctx.has_blend_buf ? EDGE_HLE_BLEND_BUF_SIZE : job->input_size;
    if (static_cast<uint32_t>(src_off) + static_cast<uint32_t>(num_runs) * 2u > src_lim) {
        ctx.err_info = src_off;
        return false;
    }

    uint32_t out_cnt = 0u;
    for (uint32_t r = 0; r < num_runs; ++r) {
        const uint16_t w = rd_be16(src + src_off + r * 2u);
        const uint32_t cnt = w & 63u;
        if (cnt == 0u) {
            continue;
        }
        const uint32_t start_v = (w >> 6) & 0x3FFu;
        if (out_cnt + cnt > EDGE_HLE_MAX_VERTS || start_v + cnt > ctx.num_verts) {
            ctx.err_info = static_cast<uint16_t>(start_v);
            return false;
        }
        for (uint32_t k = 0; k < cnt; ++k) {
            ws->bs_verts[out_cnt++] = static_cast<uint16_t>(start_v + k);
        }
    }
    ctx.bs_vert_count = out_cnt;
    return true;
}

bool handle_op28(EdgeHleContext& ctx, EdgeWorkspace* ws, const EdgeJobInput* job, const uint8_t* cmd) noexcept {
    const uint16_t sd_off = rd_be16(cmd + 2);
    const uint8_t* src = ctx.has_blend_buf ? ws->blend_buf : job->input_buf;
    const uint32_t src_lim = ctx.has_blend_buf ? EDGE_HLE_BLEND_BUF_SIZE : job->input_size;
    if (static_cast<uint32_t>(sd_off) + 2u > src_lim) {
        ctx.err_info = sd_off;
        return false;
    }
    const uint16_t len = rd_be16(src + sd_off);
    if (len < 2u || len > EDGE_HLE_BS_SD_SIZE || static_cast<uint32_t>(sd_off) + len > src_lim) {
        ctx.err_info = len;
        return false;
    }
    std::memcpy(ws->bs_sd, src + sd_off, len);
    ctx.bs_sd_size = len;
    return true;
}

bool handle_op29(EdgeHleContext& ctx, EdgeWorkspace* ws, const EdgeJobInput* job, const uint8_t* cmd) noexcept {
    const int16_t w_raw = static_cast<int16_t>(rd_be16(cmd + 4));
    const float weight = static_cast<float>(w_raw) * (1.0f / 4096.0f);
    if (weight == 0.0f || ctx.bs_vert_count == 0u) {
        return true;
    }

    const uint32_t entry_idx = cmd[1];
    const uint32_t entry_off = 8u + entry_idx * 8u;
    if (entry_off + 8u > ctx.bs_sd_size) {
        ctx.err_info = static_cast<uint16_t>(entry_idx);
        return false;
    }

    const uint8_t* e = ws->bs_sd + entry_off;
    const uint8_t aid = e[0];
    const uint8_t cnt = e[1] & 0x0Fu;
    const uint8_t flg = e[1] & 0xF0u;
    const uint16_t qoff = rd_be16(e + 2);
    const uint32_t bits[4] = {e[4], e[5], e[6], e[7]};

    if (aid == 0u || cnt > 4u) {
        ctx.err_info = aid;
        return false;
    }
    if (cnt == 0u) {
        return true;
    }
    for (int c = 0; c < 4; ++c) {
        if (bits[c] > 21u) {
            ctx.err_info = static_cast<uint16_t>(bits[c]);
            return false;
        }
    }

    const uint8_t* q_base = (flg & 0x40u) ? ws->bs_sd : ws->sd0;
    const uint32_t q_lim = (flg & 0x40u) ? ctx.bs_sd_size : ctx.sd0_size;
    const bool has_iadd = (flg & 0x20u) != 0u;
    if (static_cast<uint32_t>(qoff) + static_cast<uint32_t>(cnt) * (has_iadd ? 12u : 8u) > q_lim) {
        ctx.err_info = qoff;
        return false;
    }

    float scale[4]{}, bias[4]{};
    uint32_t iadd[4]{};
    for (uint8_t c = 0; c < cnt; ++c) {
        scale[c] = rd_be_f32(q_base + qoff + c * 4u);
        bias[c] = rd_be_f32(q_base + qoff + cnt * 4u + c * 4u);
        iadd[c] = has_iadd ? rd_be32(q_base + qoff + cnt * 8u + c * 4u) : 0u;
    }

    float* tbl = find_mutable_uniform_table(ctx, aid);
    if (!tbl) {
        ctx.err_info = aid;
        return false;
    }

    const uint8_t* src = ctx.has_blend_buf ? ws->blend_buf : job->input_buf;
    const uint32_t src_lim = ctx.has_blend_buf ? EDGE_HLE_BLEND_BUF_SIZE : job->input_size;
    const uint32_t data_off = rd_be16(cmd + 2);
    const uint32_t total_bits = bits[0] + bits[1] + bits[2] + bits[3];
    const uint32_t needed_bytes = (ctx.bs_vert_count * total_bits + 7u) >> 3;
    if (data_off + needed_bytes > src_lim) {
        ctx.err_info = static_cast<uint16_t>(data_off);
        return false;
    }

    const uint8_t* data_ptr = src + data_off;
    const uint32_t avail_bytes = src_lim - data_off;
    uint32_t bit_pos = 0u;
    const uint32_t bs_nv = ctx.bs_vert_count;
    const bool fast_word = (total_bits <= 57u);
    const uint32_t sh0 = bits[0] ? (64u - bits[0]) : 0u;
    const uint32_t sh1 = bits[1] ? (64u - bits[0] - bits[1]) : 0u;
    const uint32_t sh2 = bits[2] ? (64u - bits[0] - bits[1] - bits[2]) : 0u;
    const uint32_t sh3 = bits[3] ? (64u - bits[0] - bits[1] - bits[2] - bits[3]) : 0u;
    const uint64_t m0 = bits[0] ? ((1ULL << bits[0]) - 1ULL) : 0ULL;
    const uint64_t m1 = bits[1] ? ((1ULL << bits[1]) - 1ULL) : 0ULL;
    const uint64_t m2 = bits[2] ? ((1ULL << bits[2]) - 1ULL) : 0ULL;
    const uint64_t m3 = bits[3] ? ((1ULL << bits[3]) - 1ULL) : 0ULL;
    const __m128i v_base_i = _mm_set1_epi32(0x3F800000);
    const __m128i v_iadd = _mm_loadu_si128(reinterpret_cast<const __m128i*>(iadd));
    const __m128 v_scale = _mm_loadu_ps(scale);
    const __m128 v_bias = _mm_loadu_ps(bias);
    const __m128 v_weight = _mm_set1_ps(weight);
    const __m128 v_cnt_mask = _mm_castsi128_ps(_mm_setr_epi32(
        cnt > 0u ? -1 : 0, cnt > 1u ? -1 : 0, cnt > 2u ? -1 : 0, cnt > 3u ? -1 : 0));

    for (uint32_t i = 0; i < bs_nv; ++i) {
        const uint32_t v = ws->bs_verts[i];
        float* dst_v = tbl + v * 4u;
        const uint32_t byte_pos = bit_pos >> 3;
        if (fast_word && byte_pos + 8u <= avail_bytes) {
            const uint64_t w = rd_be64(data_ptr + byte_pos) << (bit_pos & 7u);
            bit_pos += total_bits;
            const __m128i vu = _mm_setr_epi32(
                static_cast<int32_t>((w >> sh0) & m0),
                static_cast<int32_t>((w >> sh1) & m1),
                static_cast<int32_t>((w >> sh2) & m2),
                static_cast<int32_t>((w >> sh3) & m3));
            const __m128 orig = _mm_loadu_ps(dst_v);
            const __m128i f_bits = _mm_add_epi32(_mm_or_si128(v_base_i, _mm_slli_epi32(vu, 2)), v_iadd);
            const __m128 delta = _mm_fmadd_ps(_mm_castsi128_ps(f_bits), v_scale, v_bias);
            const __m128 upd = _mm_fmadd_ps(delta, v_weight, orig);
            _mm_storeu_ps(dst_v, _mm_blendv_ps(orig, upd, v_cnt_mask));
        } else {
            for (uint32_t c = 0; c < 4u; ++c) {
                const uint32_t nb = bits[c];
                const uint32_t u = read_bits_be(data_ptr, avail_bytes, bit_pos, nb);
                bit_pos += nb;
                if (c < cnt) {
                    const uint32_t f_bits = (0x3F800000u | (u << 2)) + iadd[c];
                    const float delta = std::fmaf(std::bit_cast<float>(f_bits), scale[c], bias[c]);
                    dst_v[c] = std::fmaf(delta, weight, dst_v[c]);
                }
            }
        }
    }
    return true;
}

bool handle_op34(EdgeHleContext& ctx, EdgeWorkspace* ws, const uint8_t* cmd) noexcept {
    const uint8_t flags = cmd[1];
    if ((flags & 3u) == 0u) {
        return true;
    }
    if (ctx.num_verts == 0u || !ctx.pos_ptr || (ctx.num_idx_out % 3u) != 0u ||
        (ctx.seam_idx % 3u) != 0u || ctx.seam_idx > ctx.num_idx_out) {
        return false;
    }

    const uint32_t nv = ctx.num_verts;
    const uint32_t nv_alloc = (((nv + 3u) & ~3u) + 7u) & ~7u;
    const uint32_t total_tris = ctx.num_idx_out / 3u;
    const uint32_t seam_tris = ctx.seam_idx / 3u;
    const uint32_t real_tris = total_tris - seam_tris;
    const float* pos = ctx.pos_ptr;

    auto get_or_alloc_table = [&](uint8_t aid) noexcept -> float* {
        float* ptr = find_mutable_uniform_table(ctx, aid);
        if (ptr) {
            return ptr;
        }
        if (ctx.ut_count >= EDGE_HLE_MAX_UNIFORM_TABLES) {
            return nullptr;
        }
        ptr = reinterpret_cast<float*>(alloc_uniform_bytes(ws, ctx, nv_alloc * 16u));
        if (!ptr) {
            return nullptr;
        }
        ctx.uniform_tables[ctx.ut_count++] = EdgeUniformSlot{aid, false, ptr};
        return ptr;
    };

    auto normalize_vec3_table = [](float* tbl, uint32_t count) noexcept {
        for (uint32_t v = 0; v < count; ++v) {
            float* d = tbl + v * 4u;
            const float len2 = d[0] * d[0] + d[1] * d[1] + d[2] * d[2];
            if (len2 > 0.0f) {
                const float inv = 1.0f / std::sqrtf(len2);
                d[0] *= inv;
                d[1] *= inv;
                d[2] *= inv;
            }
        }
    };

    auto accum_normals = [&](float* norm_tbl, const uint16_t* idxs, uint32_t tot_t, uint32_t rl_t, float wt) noexcept -> bool {
        if (wt == 0.0f) return true;
        for (uint32_t pass = 0; pass < 2u; ++pass) {
            const uint32_t t0 = (pass == 0u) ? 0u : rl_t;
            const uint32_t t1 = (pass == 0u) ? rl_t : tot_t;
            const uint32_t vcnt = (pass == 0u) ? 3u : 1u;
            for (uint32_t t = t0; t < t1; ++t) {
                const uint16_t* tri = idxs + t * 4u;
                const uint32_t i0 = tri[0], i1 = tri[1], i2 = tri[2];
                if (i0 >= nv || i1 >= nv || i2 >= nv) {
                    return false;
                }
                const float* p0 = pos + i0 * 4u;
                const float* p1 = pos + i1 * 4u;
                const float* p2 = pos + i2 * 4u;
                const float e1x = p1[0] - p0[0], e1y = p1[1] - p0[1], e1z = p1[2] - p0[2];
                const float e2x = p2[0] - p0[0], e2y = p2[1] - p0[1], e2z = p2[2] - p0[2];
                const float nx = (e1y * e2z - e1z * e2y) * wt;
                const float ny = (e1z * e2x - e1x * e2z) * wt;
                const float nz = (e1x * e2y - e1y * e2x) * wt;
                for (uint32_t k = 0; k < vcnt; ++k) {
                    float* d = norm_tbl + static_cast<uint32_t>(tri[k]) * 4u;
                    d[0] += nx;
                    d[1] += ny;
                    d[2] += nz;
                }
            }
        }
        return true;
    };

    if (flags & 1u) {
        float* norm_tbl = get_or_alloc_table(2u);
        if (!norm_tbl) {
            return false;
        }
        std::memset(norm_tbl, 0, nv_alloc * 16u);
        if (!accum_normals(norm_tbl, ws->indices, total_tris, real_tris, 1.0f)) {
            return false;
        }
        normalize_vec3_table(norm_tbl, nv);
    }

    if (flags & 2u) {
        const EdgeUniformSlot* uv_slot = find_uniform_slot(ctx, 5u);
        if (!uv_slot || !uv_slot->ptr) {
            return false;
        }
        const float* uv_tbl = uv_slot->ptr;
        float* tan_tbl = get_or_alloc_table(3u);
        if (!tan_tbl) {
            return false;
        }
        std::memset(tan_tbl, 0, nv_alloc * 16u);

        auto accum_tangents = [&](const uint16_t* idxs, uint32_t tot_t, uint32_t rl_t, float wt) noexcept -> bool {
            if (wt == 0.0f) return true;
            for (uint32_t pass = 0; pass < 2u; ++pass) {
                const uint32_t t0 = (pass == 0u) ? 0u : rl_t;
                const uint32_t t1 = (pass == 0u) ? rl_t : tot_t;
                const uint32_t vcnt = (pass == 0u) ? 3u : 1u;
                for (uint32_t t = t0; t < t1; ++t) {
                    const uint16_t* tri = idxs + t * 4u;
                    const uint32_t i0 = tri[0], i1 = tri[1], i2 = tri[2];
                    if (i0 >= nv || i1 >= nv || i2 >= nv) {
                        return false;
                    }
                    const float* p0 = pos + i0 * 4u;
                    const float* p1 = pos + i1 * 4u;
                    const float* p2 = pos + i2 * 4u;
                    const float* u0 = uv_tbl + i0 * 4u;
                    const float* u1 = uv_tbl + i1 * 4u;
                    const float* u2 = uv_tbl + i2 * 4u;

                    const float e1[3] = {p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]};
                    const float e2[3] = {p2[0] - p0[0], p2[1] - p0[1], p2[2] - p0[2]};
                    const float du1 = u1[0] - u0[0], dv1 = u1[1] - u0[1];
                    const float du2 = u2[0] - u0[0], dv2 = u2[1] - u0[1];

                    const float cx = e1[1] * e2[2] - e1[2] * e2[1];
                    const float cy = e1[2] * e2[0] - e1[0] * e2[2];
                    const float cz = e1[0] * e2[1] - e1[1] * e2[0];
                    const float area = std::sqrtf(cx * cx + cy * cy + cz * cz) * wt;
                    const float det_uv = du1 * dv2 - dv1 * du2;

                    float tvec[3];
                    for (int k = 0; k < 3; ++k) {
                        const float a = dv1 * e2[k] - dv2 * e1[k];
                        const float bb = du2 * e1[k] - du1 * e2[k];
                        const float nlen2 = det_uv * det_uv + a * a + bb * bb;
                        if (nlen2 > 0.0f) {
                            const float inv_nl = 1.0f / std::sqrtf(nlen2);
                            const float c_det = det_uv * inv_nl;
                            const float c_a = a * inv_nl;
                            const float denom = (c_det == 0.0f) ? 1.0f : c_det;
                            tvec[k] = (-c_a) / denom;
                        } else {
                            tvec[k] = 0.0f;
                        }
                    }

                    for (uint32_t k = 0; k < vcnt; ++k) {
                        float* d = tan_tbl + static_cast<uint32_t>(tri[k]) * 4u;
                        d[0] += area * tvec[0];
                        d[1] += area * tvec[1];
                        d[2] += area * tvec[2];
                        d[3] = 1.0f;
                    }
                }
            }
            return true;
        };

        if (!accum_tangents(ws->indices, total_tris, real_tris, 1.0f)) {
            return false;
        }
        normalize_vec3_table(tan_tbl, nv);
    }

    return true;
}

bool handle_op35(EdgeHleContext& ctx, EdgeWorkspace* ws) noexcept {
    if (!ctx.has_morph_targets || ctx.lod_morph_count == 0u) {
        return true;
    }
    const float w = (ctx.morph_weight > 0.0f) ? ctx.morph_weight : 0.0f;
    if (w >= 1.0f) {
        return true;
    }
    const float t = 1.0f - w;
    const uint32_t cnt = std::min(ctx.lod_morph_count, ctx.morph_target_count);
    const uint32_t base_v = ctx.lod_start_vert;
    if (base_v + cnt > ctx.num_verts) {
        return false;
    }

    const __m128 vt = _mm_set1_ps(t);
    for (uint32_t u = 0; u < ctx.ut_count; ++u) {
        float* tbl = ctx.uniform_tables[u].ptr;
        for (uint32_t i = 0; i < cnt; ++i) {
            const uint32_t vs = base_v + i;
            const uint32_t vd = ws->morph_targets[i];
            if (vd >= ctx.num_verts) {
                return false;
            }
            const __m128 v_src = _mm_loadu_ps(tbl + vs * 4u);
            const __m128 v_dst = _mm_loadu_ps(tbl + vd * 4u);
            _mm_storeu_ps(tbl + vs * 4u, _mm_fmadd_ps(vt, _mm_sub_ps(v_dst, v_src), v_src));
        }
    }
    return true;
}

bool handle_cull(EdgeHleContext& ctx, EdgeWorkspace* ws, bool is_compact_op38) noexcept {
    if (!ctx.has_vp || !ctx.pos_ptr || ctx.num_active_verts > EDGE_HLE_MAX_VERTS) {
        return true;
    }

    float M[16];
    if (ctx.has_local_mat) {
        for (int i = 0; i < 4; ++i) {
            const float m0 = ctx.mvp[i * 4 + 0], m1 = ctx.mvp[i * 4 + 1],
                        m2 = ctx.mvp[i * 4 + 2], m3 = ctx.mvp[i * 4 + 3];
            for (int j = 0; j < 4; ++j) {
                float acc = ctx.local_mat[0 * 4 + j] * m0;
                acc = std::fmaf(m1, ctx.local_mat[1 * 4 + j], acc);
                acc = std::fmaf(m2, ctx.local_mat[2 * 4 + j], acc);
                acc = std::fmaf(m3, ctx.local_mat[3 * 4 + j], acc);
                M[i * 4 + j] = acc;
            }
        }
    } else {
        std::memcpy(M, ctx.mvp, sizeof(M));
    }

    const bool is_msaa4 = ((ctx.cull_mode | 4u) == 5u);
    const float base_bias = (is_msaa4 ? 0.3125f : 0.5f) +
                            (ctx.cull_mode > 0u ? std::bit_cast<float>(0xBE80BE80u) : 0.0f);
    const float sw = static_cast<float>(ctx.s_right - ctx.s_left);
    const float sh = static_cast<float>(ctx.s_bot - ctx.s_top);
    const float ox = ctx.vpt[1] - static_cast<float>(ctx.s_left) + base_bias;
    const float oy = ctx.vpt[3] - static_cast<float>(ctx.s_top) + base_bias;
    const float vsx = ctx.vpt[0];
    const float vsy = ctx.vpt[2];

    float r0[4], r1[4];
    const float* r2 = M + 8;
    const float* r3 = M + 12;
    for (int j = 0; j < 4; ++j) {
        r0[j] = std::fmaf(M[0 + j], vsx, M[12 + j] * ox);
        r1[j] = std::fmaf(M[4 + j], vsy, M[12 + j] * oy);
    }

    // Transform active vertices using AVX2+FMA (0xD2B0) into ws->cull_verts:
    // [sx, sy, bitcast<float>(clip_mask), pad]
    const uint32_t nv = ctx.num_active_verts;
    const __m256 vr0_0 = _mm256_set1_ps(r0[0]), vr0_1 = _mm256_set1_ps(r0[1]), vr0_2 = _mm256_set1_ps(r0[2]), vr0_3 = _mm256_set1_ps(r0[3]);
    const __m256 vr1_0 = _mm256_set1_ps(r1[0]), vr1_1 = _mm256_set1_ps(r1[1]), vr1_2 = _mm256_set1_ps(r1[2]), vr1_3 = _mm256_set1_ps(r1[3]);
    const __m256 vr2_0 = _mm256_set1_ps(r2[0]), vr2_1 = _mm256_set1_ps(r2[1]), vr2_2 = _mm256_set1_ps(r2[2]), vr2_3 = _mm256_set1_ps(r2[3]);
    const __m256 vr3_0 = _mm256_set1_ps(r3[0]), vr3_1 = _mm256_set1_ps(r3[1]), vr3_2 = _mm256_set1_ps(r3[2]), vr3_3 = _mm256_set1_ps(r3[3]);

    const __m256 v_abs = _mm256_castsi256_ps(_mm256_set1_epi32(0x7FFFFFFF));
    const __m256 v_sign = _mm256_castsi256_ps(_mm256_set1_epi32(0x80000000));
    const __m256 v_one = _mm256_set1_ps(1.0f);
    const __m256 v_zero = _mm256_setzero_ps();
    const __m256 v_fltmax = _mm256_set1_ps(FLT_MAX);
    const __m256 v_sw = _mm256_set1_ps(sw);
    const __m256 v_sh = _mm256_set1_ps(sh);
    const __m256 v_neg_sub = _mm256_set1_ps(-0.015625f);

    for (uint32_t v = 0; v < nv; v += 8u) {
        __m256 px, py, pz, pw_unused;
        load_aos_to_soa4(ctx.pos_ptr + v * 4u, px, py, pz, pw_unused);

        const __m256 tx = _mm256_fmadd_ps(px, vr0_0, _mm256_fmadd_ps(py, vr0_1, _mm256_fmadd_ps(pz, vr0_2, vr0_3)));
        const __m256 ty = _mm256_fmadd_ps(px, vr1_0, _mm256_fmadd_ps(py, vr1_1, _mm256_fmadd_ps(pz, vr1_2, vr1_3)));
        const __m256 tz = _mm256_fmadd_ps(px, vr2_0, _mm256_fmadd_ps(py, vr2_1, _mm256_fmadd_ps(pz, vr2_2, vr2_3)));
        const __m256 tw = _mm256_fmadd_ps(px, vr3_0, _mm256_fmadd_ps(py, vr3_1, _mm256_fmadd_ps(pz, vr3_2, vr3_3)));

        const __m256 aw = _mm256_and_ps(tw, v_abs);
        const __m256 inv_w = _mm256_min_ps(_mm256_div_ps(v_one, aw), v_fltmax);
        const __m256 nw = _mm256_and_ps(_mm256_cmp_ps(tw, v_zero, _CMP_LT_OQ), v_one);

        const __m256 sx = _mm256_fmadd_ps(nw, v_sw, _mm256_fmadd_ps(tx, inv_w, v_neg_sub));
        const __m256 sy = _mm256_fmadd_ps(nw, v_sh, _mm256_fmadd_ps(ty, inv_w, v_neg_sub));

        const __m256i m_negw = _mm256_and_si256(_mm256_castps_si256(_mm256_cmp_ps(tw, v_zero, _CMP_LT_OQ)), _mm256_set1_epi32(1));
        const __m256 neg_aw = _mm256_xor_ps(aw, v_sign);
        const __m256i m_zgt = _mm256_and_si256(_mm256_castps_si256(_mm256_cmp_ps(tz, aw, _CMP_GT_OQ)), _mm256_set1_epi32(2));
        const __m256i m_zlt = _mm256_and_si256(_mm256_castps_si256(_mm256_cmp_ps(neg_aw, tz, _CMP_GT_OQ)), _mm256_set1_epi32(4));
        const __m256 clip_flags = _mm256_castsi256_ps(_mm256_or_si256(m_negw, _mm256_or_si256(m_zgt, m_zlt)));

        store_soa4_to_aos(ws->cull_verts + v * 4u, sx, sy, clip_flags, v_zero);
    }

    const uint32_t num_tris = (ctx.num_idx_out > ctx.seam_idx) ? ((ctx.num_idx_out - ctx.seam_idx) / 3u) : 0u;
    const float* cv = ws->cull_verts;
    uint16_t* idx = ws->indices;
    const float eps_mul = std::bit_cast<float>(0x34000000u);
    const float eps_add = std::bit_cast<float>(0x28800000u);
    const int mask_sub = (ctx.cull_mode > 0u) ? -1 : -2;
    const uint32_t clip_and_mask = ctx.no_clip ? 1u : 7u;
    const bool check_winding = !ctx.op5_disable_backface;
    const bool flip_wind = (ctx.front_face != 0u);
    static const bool subpixel_cull = [] {
        const char* e = std::getenv("EDGE_SUBPIXEL_CULL");
        return e && e[0] == '1';
    }();

    uint32_t kept = 0u;
    uint32_t t = 0u;
    if (num_tris >= 8u) {
        const __m256 v_sw = _mm256_set1_ps(sw);
        const __m256 v_sh = _mm256_set1_ps(sh);
        const __m256 v_zero_f = _mm256_setzero_ps();
        const __m256i v_zero_i = _mm256_setzero_si256();
        const __m256i v_one_i = _mm256_set1_epi32(1);
        const __m256i v_clip_m = _mm256_set1_epi32(static_cast<int32_t>(clip_and_mask));
        const __m256 v_abs_f = _mm256_castsi256_ps(_mm256_set1_epi32(0x7FFFFFFF));
        const __m256 v_sign_f = _mm256_castsi256_ps(_mm256_set1_epi32(static_cast<int32_t>(0x80000000u)));
        const __m256 v_eps_mul = _mm256_set1_ps(eps_mul);
        const __m256 v_eps_add = _mm256_set1_ps(eps_add);
        const __m256 v_two = _mm256_set1_ps(2.0f);
        const __m256 v_subp = _mm256_set1_ps(0.03125f);
        const __m256i v_mask_sub = _mm256_set1_epi32(mask_sub);

        auto load_cull8 = [&](const uint16_t* ids, __m256& ox, __m256& oy, __m256i& of) noexcept {
            const __m256 r04 = _mm256_insertf128_ps(_mm256_castps128_ps256(_mm_loadu_ps(cv + static_cast<uint32_t>(ids[0]) * 4u)), _mm_loadu_ps(cv + static_cast<uint32_t>(ids[4]) * 4u), 1);
            const __m256 r15 = _mm256_insertf128_ps(_mm256_castps128_ps256(_mm_loadu_ps(cv + static_cast<uint32_t>(ids[1]) * 4u)), _mm_loadu_ps(cv + static_cast<uint32_t>(ids[5]) * 4u), 1);
            const __m256 r26 = _mm256_insertf128_ps(_mm256_castps128_ps256(_mm_loadu_ps(cv + static_cast<uint32_t>(ids[2]) * 4u)), _mm_loadu_ps(cv + static_cast<uint32_t>(ids[6]) * 4u), 1);
            const __m256 r37 = _mm256_insertf128_ps(_mm256_castps128_ps256(_mm_loadu_ps(cv + static_cast<uint32_t>(ids[3]) * 4u)), _mm_loadu_ps(cv + static_cast<uint32_t>(ids[7]) * 4u), 1);
            const __m256 t0 = _mm256_unpacklo_ps(r04, r15);
            const __m256 t1 = _mm256_unpackhi_ps(r04, r15);
            const __m256 t2 = _mm256_unpacklo_ps(r26, r37);
            const __m256 t3 = _mm256_unpackhi_ps(r26, r37);
            ox = _mm256_shuffle_ps(t0, t2, _MM_SHUFFLE(1, 0, 1, 0));
            oy = _mm256_shuffle_ps(t0, t2, _MM_SHUFFLE(3, 2, 3, 2));
            of = _mm256_castps_si256(_mm256_shuffle_ps(t1, t3, _MM_SHUFFLE(1, 0, 1, 0)));
        };

        for (; t + 8u <= num_tris; t += 8u) {
            uint16_t ti0[8], ti1[8], ti2[8];
            for (uint32_t k = 0; k < 8u; ++k) {
                ti0[k] = idx[(t + k) * 4u + 0u];
                ti1[k] = idx[(t + k) * 4u + 1u];
                ti2[k] = idx[(t + k) * 4u + 2u];
            }
            __m256 x0, y0, x1, y1, x2, y2;
            __m256i f0, f1, f2;
            load_cull8(ti0, x0, y0, f0);
            load_cull8(ti1, x1, y1, f1);
            load_cull8(ti2, x2, y2, f2);

            const __m256i f_and = _mm256_and_si256(f0, _mm256_and_si256(f1, f2));
            __m256i v_surv = _mm256_cmpeq_epi32(_mm256_and_si256(f_and, v_clip_m), v_zero_i);

            const __m256 min_x = _mm256_min_ps(x0, _mm256_min_ps(x1, x2));
            const __m256 max_x = _mm256_max_ps(x0, _mm256_max_ps(x1, x2));
            const __m256 min_y = _mm256_min_ps(y0, _mm256_min_ps(y1, y2));
            const __m256 max_y = _mm256_max_ps(y0, _mm256_max_ps(y1, y2));

            const __m256 out_frust = _mm256_or_ps(
                _mm256_or_ps(_mm256_cmp_ps(max_x, v_zero_f, _CMP_LT_OQ), _mm256_cmp_ps(min_x, v_sw, _CMP_GT_OQ)),
                _mm256_or_ps(_mm256_cmp_ps(max_y, v_zero_f, _CMP_LT_OQ), _mm256_cmp_ps(min_y, v_sh, _CMP_GT_OQ)));
            v_surv = _mm256_andnot_si256(_mm256_castps_si256(out_frust), v_surv);

            const __m256i f_or = _mm256_or_si256(f0, _mm256_or_si256(f1, f2));
            const __m256i no_negw = _mm256_cmpeq_epi32(_mm256_and_si256(f_or, v_one_i), v_zero_i);

            if (check_winding) {
                const __m256 dx02 = _mm256_sub_ps(x0, x2);
                const __m256 dy02 = _mm256_sub_ps(y0, y2);
                const __m256 dx12 = _mm256_sub_ps(x1, x2);
                const __m256 dy12 = _mm256_sub_ps(y1, y2);
                const __m256 perim = _mm256_add_ps(
                    _mm256_add_ps(_mm256_and_ps(dx02, v_abs_f), _mm256_and_ps(dx12, v_abs_f)),
                    _mm256_add_ps(_mm256_and_ps(dy02, v_abs_f), _mm256_and_ps(dy12, v_abs_f)));
                const __m256 eps = _mm256_fmadd_ps(perim, v_eps_mul, v_eps_add);
                const __m256 neg_dy12 = _mm256_xor_ps(dy12, v_sign_f);
                const __m256 det_plus_eps = _mm256_fmadd_ps(dx12, dy02, _mm256_fmadd_ps(neg_dy12, dx02, eps));
                const __m256 signed_det = flip_wind ? _mm256_xor_ps(det_plus_eps, v_sign_f) : det_plus_eps;
                const __m256 wind_rej = _mm256_or_ps(
                    _mm256_cmp_ps(det_plus_eps, eps, _CMP_EQ_OQ),
                    _mm256_cmp_ps(signed_det, v_zero_f, _CMP_LT_OQ));
                v_surv = _mm256_andnot_si256(_mm256_and_si256(no_negw, _mm256_castps_si256(wind_rej)), v_surv);
            }

            if (subpixel_cull && !is_msaa4) {
                const __m256i min_ix = _mm256_cvttps_epi32(_mm256_mul_ps(min_x, v_two));
                const __m256i max_ix = _mm256_and_si256(_mm256_cvttps_epi32(_mm256_mul_ps(_mm256_add_ps(max_x, v_subp), v_two)), v_mask_sub);
                const __m256i min_iy = _mm256_cvttps_epi32(_mm256_mul_ps(min_y, v_two));
                const __m256i max_iy = _mm256_and_si256(_mm256_cvttps_epi32(_mm256_mul_ps(_mm256_add_ps(max_y, v_subp), v_two)), v_mask_sub);
                const __m256i cov_ok = _mm256_and_si256(_mm256_cmpgt_epi32(max_ix, min_ix), _mm256_cmpgt_epi32(max_iy, min_iy));
                const __m256i sub_rej = _mm256_andnot_si256(cov_ok, no_negw);
                v_surv = _mm256_andnot_si256(sub_rej, v_surv);
            }

            uint32_t smask = static_cast<uint32_t>(_mm256_movemask_ps(_mm256_castsi256_ps(v_surv)));
            if (!smask) continue;

            if (subpixel_cull && is_msaa4) {
                alignas(32) float aminx[8], amaxx[8], aminy[8], amaxy[8];
                alignas(32) int32_t af_or[8];
                _mm256_store_ps(aminx, min_x);
                _mm256_store_ps(amaxx, max_x);
                _mm256_store_ps(aminy, min_y);
                _mm256_store_ps(amaxy, max_y);
                _mm256_store_si256(reinterpret_cast<__m256i*>(af_or), f_or);
                while (smask) {
                    const uint32_t lane = static_cast<uint32_t>(__builtin_ctz(smask));
                    smask &= smask - 1u;
                    bool keep = true;
                    if ((af_or[lane] & 1) == 0) {
                        const int fx0 = static_cast<int>(std::truncf(aminx[lane] * 4.0f));
                        const int fx1 = static_cast<int>(std::truncf((amaxx[lane] + 0.03125f) * 4.0f));
                        const int fy0 = static_cast<int>(std::truncf(aminy[lane] * 4.0f));
                        const int fy1 = static_cast<int>(std::truncf((amaxy[lane] + 0.03125f) * 4.0f));
                        if (fx0 >= fx1 || fy0 >= fy1) {
                            keep = false;
                        } else if ((fx0 >> 2) == (fx1 >> 2) && (fy0 >> 2) == (fy1 >> 2)) {
                            const uint32_t x_row = (kMsaa4SubpixelTable[0][fy0 & 3] >> ((fx0 & 3) * 8)) & 0xFFu;
                            const uint32_t cov_ok = (static_cast<uint32_t>(fx1) > (x_row & 3u) + static_cast<uint32_t>(fx0 & ~3));
                            if (!cov_ok && (kMsaa4SubpixelTable[(fy0 & 3) * 4 + (fy1 & 3)][fx0 & 3] == 0xFFFFFFFFu)) {
                                keep = false;
                            }
                        }
                    }
                    if (keep) {
                        const uint16_t i0 = ti0[lane], i1 = ti1[lane], i2 = ti2[lane];
                        idx[kept * 4u + 0u] = i0;
                        idx[kept * 4u + 1u] = i1;
                        idx[kept * 4u + 2u] = i2;
                        idx[kept * 4u + 3u] = i0;
                        kept++;
                    }
                }
            } else {
                while (smask) {
                    const uint32_t lane = static_cast<uint32_t>(__builtin_ctz(smask));
                    smask &= smask - 1u;
                    const uint16_t i0 = ti0[lane], i1 = ti1[lane], i2 = ti2[lane];
                    idx[kept * 4u + 0u] = i0;
                    idx[kept * 4u + 1u] = i1;
                    idx[kept * 4u + 2u] = i2;
                    idx[kept * 4u + 3u] = i0;
                    kept++;
                }
            }
        }
    }
    for (; t < num_tris; ++t) {
        const uint16_t i0 = idx[t * 4u + 0u];
        const uint16_t i1 = idx[t * 4u + 1u];
        const uint16_t i2 = idx[t * 4u + 2u];

        const float* v0 = cv + static_cast<uint32_t>(i0) * 4u;
        const float* v1 = cv + static_cast<uint32_t>(i1) * 4u;
        const float* v2 = cv + static_cast<uint32_t>(i2) * 4u;

        const uint32_t f0 = std::bit_cast<uint32_t>(v0[2]);
        const uint32_t f1 = std::bit_cast<uint32_t>(v1[2]);
        const uint32_t f2 = std::bit_cast<uint32_t>(v2[2]);

        bool survive = ((f0 & f1 & f2 & clip_and_mask) == 0u);

        const float x0 = v0[0], y0 = v0[1];
        const float x1 = v1[0], y1 = v1[1];
        const float x2 = v2[0], y2 = v2[1];

        const float min_x = std::min(x0, std::min(x1, x2));
        const float max_x = std::max(x0, std::max(x1, x2));
        const float min_y = std::min(y0, std::min(y1, y2));
        const float max_y = std::max(y0, std::max(y1, y2));

        survive = survive && !(max_x < 0.0f || min_x > sw || max_y < 0.0f || min_y > sh);

        if (survive && ((f0 | f1 | f2) & 1u) == 0u) {
            if (check_winding) {
                const float dx02 = x0 - x2;
                const float dy02 = y0 - y2;
                const float dx12 = x1 - x2;
                const float dy12 = y1 - y2;
                const float perim = std::fabsf(dx02) + std::fabsf(dx12) + std::fabsf(dy02) + std::fabsf(dy12);
                const float eps = std::fmaf(perim, eps_mul, eps_add);
                // SPU computes fma(dx12, dy02, fnms(dy12, dx02, eps)) == (dx12*dy02 - dy12*dx02 + eps)
                const float det_plus_eps = std::fmaf(dx12, dy02, std::fmaf(-dy12, dx02, eps));
                const float signed_det = flip_wind ? -det_plus_eps : det_plus_eps;
                if (det_plus_eps == eps || signed_det < 0.0f) {
                    survive = false;
                }
            }

            if (survive && subpixel_cull) {
                if (is_msaa4) {
                    const int fx0 = static_cast<int>(std::truncf(min_x * 4.0f));
                    const int fx1 = static_cast<int>(std::truncf((max_x + 0.03125f) * 4.0f));
                    const int fy0 = static_cast<int>(std::truncf(min_y * 4.0f));
                    const int fy1 = static_cast<int>(std::truncf((max_y + 0.03125f) * 4.0f));
                    if (fx0 >= fx1 || fy0 >= fy1) {
                        survive = false;
                    } else if ((fx0 >> 2) == (fx1 >> 2) && (fy0 >> 2) == (fy1 >> 2)) {
                        const uint32_t x_row = (kMsaa4SubpixelTable[0][fy0 & 3] >> ((fx0 & 3) * 8)) & 0xFFu;
                        const uint32_t cov_ok = (static_cast<uint32_t>(fx1) > (x_row & 3u) + static_cast<uint32_t>(fx0 & ~3));
                        if (!cov_ok && (kMsaa4SubpixelTable[(fy0 & 3) * 4 + (fy1 & 3)][fx0 & 3] == 0xFFFFFFFFu)) {
                            survive = false;
                        }
                    }
                } else {
                    const int min_ix = static_cast<int>(std::truncf(min_x * 2.0f));
                    const int max_ix = static_cast<int>(std::truncf((max_x + 0.03125f) * 2.0f)) & mask_sub;
                    const int min_iy = static_cast<int>(std::truncf(min_y * 2.0f));
                    const int max_iy = static_cast<int>(std::truncf((max_y + 0.03125f) * 2.0f)) & mask_sub;
                    if (!(min_ix < max_ix && min_iy < max_iy)) {
                        survive = false;
                    }
                }
            }
        }

        // Branchlessly speculatively store at idx[kept] and advance kept by survive (matches SPU 0xD540).
        idx[kept * 4u + 0u] = i0;
        idx[kept * 4u + 1u] = i1;
        idx[kept * 4u + 2u] = i2;
        idx[kept * 4u + 3u] = i0;
        kept += survive ? 1u : 0u;
    }

    ctx.num_idx_out = kept * 3u;
    ctx.seam_idx = 0u;

    if (is_compact_op38) {
        std::memset(ws->old_to_new, 0xFF, nv * sizeof(uint16_t));
        for (uint32_t t = 0; t < kept; ++t) {
            ws->old_to_new[idx[t * 4u + 0u]] = 1u;
            ws->old_to_new[idx[t * 4u + 1u]] = 1u;
            ws->old_to_new[idx[t * 4u + 2u]] = 1u;
        }
        const uint32_t aligned_nv = (nv + 3u) & ~3u;
        uint32_t vis_cnt = 0u;
        for (int32_t blk = static_cast<int32_t>(aligned_nv) - 4; blk >= 0; blk -= 4) {
            for (uint32_t k = 0; k < 4u; ++k) {
                const uint32_t v = static_cast<uint32_t>(blk) + k;
                if (v < nv && ws->old_to_new[v] != 0xFFFFu) {
                    ws->old_to_new[v] = static_cast<uint16_t>(vis_cnt);
                    ws->vis_verts[vis_cnt++] = static_cast<uint16_t>(v);
                }
            }
        }
        const uint32_t vis_pad = ((vis_cnt + 7u) & ~7u);
        if (vis_pad <= EDGE_HLE_MAX_VERTS) {
            for (uint32_t v = vis_cnt; v < vis_pad; ++v) {
                ws->vis_verts[v] = 0u;
            }
        }
        for (uint32_t t = 0; t < kept; ++t) {
            idx[t * 4u + 0u] = ws->old_to_new[idx[t * 4u + 0u]];
            idx[t * 4u + 1u] = ws->old_to_new[idx[t * 4u + 1u]];
            idx[t * 4u + 2u] = ws->old_to_new[idx[t * 4u + 2u]];
            idx[t * 4u + 3u] = 0u;
        }
        ctx.has_vis_verts = true;
        ctx.vis_vert_count = vis_cnt;
    }

    return true;
}

bool handle_op45(EdgeHleContext& ctx, EdgeWorkspace* ws, const EdgeJobInput* job, const uint8_t* cmd) noexcept {
    const uint16_t off = rd_be16(cmd + 2);
    if (static_cast<uint32_t>(off) + 80u > job->input_size) {
        return false;
    }
    const uint8_t* p = job->input_buf + off;
    for (uint32_t i = 0; i < 16u; ++i) {
        ws->light_positions[i] = rd_be_f32(p + i * 4u);
    }
    const uint32_t nocc = rd_be32(p + 64u);
    if (nocc > EDGE_HLE_MAX_OCCLUDERS ||
        static_cast<uint32_t>(off) + 80u + nocc * 64u > job->input_size) {
        return false;
    }
    for (uint32_t m = 0; m < nocc * 16u; ++m) {
        ws->occluder_mats[m] = rd_be_f32(p + 80u + m * 4u);
    }
    ctx.num_occluders = nocc;
    return true;
}

bool handle_op46(EdgeHleContext& ctx, EdgeWorkspace* ws) noexcept {
    if (ctx.ut_count >= EDGE_HLE_MAX_UNIFORM_TABLES) {
        return false;
    }
    const uint32_t live_nv = ctx.has_vis_verts ? ctx.vis_vert_count : ctx.num_active_verts;
    const uint32_t nv_alloc = std::max(8u, (((live_nv + 3u) & ~3u) + 7u) & ~7u);
    float* dst = reinterpret_cast<float*>(alloc_uniform_bytes(ws, ctx, nv_alloc * 16u));
    if (!dst) {
        return false;
    }
    std::memset(dst, 0, nv_alloc * 16u);
    ctx.uniform_tables[ctx.ut_count++] = EdgeUniformSlot{41u, ctx.has_vis_verts, dst};
    return true;
}

bool handle_op39(EdgeHleContext& ctx, EdgeWorkspace* ws) noexcept {
    ctx.has_op39 = true;
    const uint32_t num_tris = (ctx.num_idx_out > ctx.seam_idx) ? ((ctx.num_idx_out - ctx.seam_idx) / 3u) : 0u;
    const uint32_t raw_bytes = ((num_tris + 7u) >> 3) * 48u;
    ctx.idx_stage_off = ctx.stage_used;
    if (raw_bytes == 0u) {
        return true;
    }
    if (ctx.stage_used + raw_bytes > EDGE_HLE_STAGE_CAPACITY) {
        return false;
    }

    const uint16_t* src = ws->indices;
    uint8_t* dst = ws->out_stage + ctx.stage_used;
    const uint32_t tri_blocks = (num_tris + 7u) & ~7u;

    // Pack 2 LE [i0, i1, i2, 0] quads per 128-bit lane -> 12 BE bytes per lane.
    const __m256i shuf = _mm256_setr_epi8(
        1, 0, 3, 2, 5, 4, 9, 8, 11, 10, 13, 12, -1, -1, -1, -1,
        1, 0, 3, 2, 5, 4, 9, 8, 11, 10, 13, 12, -1, -1, -1, -1);

    uint32_t t = 0;
    for (; t < tri_blocks; t += 4u) {
        const __m256i v = _mm256_loadu_si256(reinterpret_cast<const __m256i*>(src + t * 4u));
        const __m256i p = _mm256_shuffle_epi8(v, shuf);
        // out_stage has +256 B slack so 16-byte stores (advancing by 12 B) never overflow.
        _mm_storeu_si128(reinterpret_cast<__m128i*>(dst + t * 6u), _mm256_castsi256_si128(p));
        _mm_storeu_si128(reinterpret_cast<__m128i*>(dst + t * 6u + 12u), _mm256_extracti128_si256(p, 1));
    }

    ctx.stage_used += raw_bytes;
    return true;
}

EdgeJobStatus handle_op42(EdgeHleContext& ctx, EdgeWorkspace* ws, const EdgeHostOps* ops, const uint8_t* cmd) noexcept {
    const uint32_t stream_idx = (cmd[1] >> 4) & 7u;
    if (ctx.sd0_size < 4u + stream_idx * 2u) {
        ctx.err_info = static_cast<uint16_t>(stream_idx);
        return EDGE_HLE_ERROR;
    }

    const uint16_t s_off = rd_be16(ws->sd0 + 2u + stream_idx * 2u);
    if (s_off == 0u || static_cast<uint32_t>(s_off) + 4u > ctx.sd0_size) {
        ctx.err_info = s_off;
        return EDGE_HLE_ERROR;
    }
    const uint16_t n_attr = rd_be16(ws->sd0 + s_off);
    const uint16_t stride = rd_be16(ws->sd0 + s_off + 2);
    const uint32_t q_table_off = static_cast<uint32_t>(s_off) + 4u + static_cast<uint32_t>(n_attr) * 4u;
    const uint32_t live_nv = ctx.has_vis_verts ? ctx.vis_vert_count : ctx.num_active_verts;
    const uint32_t nv = (live_nv + 3u) & ~3u;
    const uint32_t vert_bytes = nv * stride;

    if (vert_bytes > EDGE_HLE_STAGE_CAPACITY) {
        return EDGE_HLE_ERROR;
    }
    const uint32_t aligned_stage = (ctx.stage_used + 15u) & ~15u;
    if (aligned_stage + vert_bytes > EDGE_HLE_STAGE_CAPACITY) {
        uint32_t flushed_ea = 0;
        EdgeJobStatus st = flush_staging(ctx, ws, ops, &flushed_ea);
        if (st != EDGE_HLE_OK) {
            return st;
        }
        resolve_flushed_refs(ctx, flushed_ea);
    } else if (aligned_stage > ctx.stage_used) {
        std::memset(ws->out_stage + ctx.stage_used, 0, aligned_stage - ctx.stage_used);
        ctx.stage_used = aligned_stage;
    }

    ctx.has_stream[stream_idx] = true;
    ctx.vert_flushed[stream_idx] = false;
    ctx.vert_stage_off[stream_idx] = ctx.stage_used;
    uint8_t* vbase = ws->out_stage + ctx.stage_used;
    std::memset(vbase, 0, vert_bytes);
    ctx.stage_used += vert_bytes;

    for (uint16_t ai = 0; ai < n_attr; ++ai) {
        const uint32_t w = rd_be32(ws->sd0 + s_off + 4u + ai * 4u);
        const uint8_t aid = static_cast<uint8_t>((w >> 24) & 0xFFu);
        const uint8_t fmt = static_cast<uint8_t>((w >> 20) & 0xFu);
        const uint8_t cnt = static_cast<uint8_t>((w >> 16) & 0xFu);
        const uint8_t flg = static_cast<uint8_t>((w >> 12) & 0xFu);
        const uint8_t qidx = static_cast<uint8_t>((w >> 8) & 0xFu);
        const uint32_t off = w & 0xFFu;

        const EdgeUniformSlot* slot = find_uniform_slot(ctx, aid);
        if (!slot || !slot->ptr) {
            // SPU 0x00010D20 skips any missing uniform attribute slot, leaving its output bytes zeroed.
            continue;
        }
        const float* tbl = slot->ptr;
        const bool do_gather = ctx.has_vis_verts && !slot->is_compacted;

        auto load_attr8 = [&](uint32_t v, __m256& fx, __m256& fy, __m256& fz, __m256& fw) noexcept {
            if (!do_gather) {
                load_aos_to_soa4(tbl + v * 4u, fx, fy, fz, fw);
            } else {
                alignas(32) float tmp[32];
                for (uint32_t l = 0; l < 8u; ++l) {
                    const uint32_t src_v = (v + l < nv) ? ws->vis_verts[v + l] : 0u;
                    std::memcpy(&tmp[l * 4u], tbl + src_v * 4u, 16);
                }
                load_aos_to_soa4(tmp, fx, fy, fz, fw);
            }
        };

        float inv_scale[4] = {1.0f, 1.0f, 1.0f, 1.0f};
        float base_bias[4] = {0.0f, 0.0f, 0.0f, 0.0f};
        if (flg & 8u) {
            const uint16_t qoff = rd_be16(ws->sd0 + q_table_off + qidx * 2u);
            for (uint8_t k = 0; k < cnt && k < 4u; ++k) {
                const float qs = rd_be_f32(ws->sd0 + qoff + k * 4u);
                const float qb = rd_be_f32(ws->sd0 + qoff + cnt * 4u + k * 4u);
                inv_scale[k] = s_rcp_f32(qs);
                base_bias[k] = -qb * inv_scale[k];
            }
        }

        const float fsc = kOutFmtScale[fmt & 7u];
        const float fbs = kOutFmtBias[fmt & 7u];
        float sc[4], bs[4];
        for (int k = 0; k < 4; ++k) {
            sc[k] = inv_scale[k] * fsc;
            bs[k] = std::fmaf(base_bias[k], fsc, fbs);
        }

        const __m256 vsc0 = _mm256_set1_ps(sc[0]), vsc1 = _mm256_set1_ps(sc[1]), vsc2 = _mm256_set1_ps(sc[2]), vsc3 = _mm256_set1_ps(sc[3]);
        const __m256 vbs0 = _mm256_set1_ps(bs[0]), vbs1 = _mm256_set1_ps(bs[1]), vbs2 = _mm256_set1_ps(bs[2]), vbs3 = _mm256_set1_ps(bs[3]);

        uint8_t* attr_dst = vbase + off;

        switch (fmt) {
        case 0u: { // F32
            const bool do_scale = (flg & 8u) != 0u;
            const __m256i bswap_mask = _mm256_setr_epi8(
                3, 2, 1, 0, 7, 6, 5, 4, 11, 10, 9, 8, 15, 14, 13, 12,
                3, 2, 1, 0, 7, 6, 5, 4, 11, 10, 9, 8, 15, 14, 13, 12);
            for (uint32_t v = 0; v < nv; v += 8u) {
                __m256 fx, fy, fz, fw;
                load_attr8(v, fx, fy, fz, fw);
                if (do_scale) {
                    fx = _mm256_fmadd_ps(fx, vsc0, vbs0);
                    fy = _mm256_fmadd_ps(fy, vsc1, vbs1);
                    fz = _mm256_fmadd_ps(fz, vsc2, vbs2);
                    fw = _mm256_fmadd_ps(fw, vsc3, vbs3);
                }
                const __m256i sx = _mm256_shuffle_epi8(_mm256_castps_si256(fx), bswap_mask);
                const __m256i sy = _mm256_shuffle_epi8(_mm256_castps_si256(fy), bswap_mask);
                const __m256i sz = _mm256_shuffle_epi8(_mm256_castps_si256(fz), bswap_mask);
                const __m256i sw = _mm256_shuffle_epi8(_mm256_castps_si256(fw), bswap_mask);
                alignas(32) uint32_t bx[8], by[8], bz[8], bw[8];
                _mm256_store_si256(reinterpret_cast<__m256i*>(bx), sx);
                _mm256_store_si256(reinterpret_cast<__m256i*>(by), sy);
                _mm256_store_si256(reinterpret_cast<__m256i*>(bz), sz);
                _mm256_store_si256(reinterpret_cast<__m256i*>(bw), sw);
                const uint32_t rem = (v + 8u <= nv) ? 8u : (nv - v);
                for (uint32_t l = 0; l < rem; ++l) {
                    uint8_t* p = attr_dst + (v + l) * stride;
                    if (cnt > 0u) std::memcpy(p + 0,  &bx[l], 4);
                    if (cnt > 1u) std::memcpy(p + 4,  &by[l], 4);
                    if (cnt > 2u) std::memcpy(p + 8,  &bz[l], 4);
                    if (cnt > 3u) std::memcpy(p + 12, &bw[l], 4);
                }
            }
            break;
        }
        case 1u: { // F16
            for (uint32_t v = 0; v < nv; v += 8u) {
                __m256 fx, fy, fz, fw;
                load_attr8(v, fx, fy, fz, fw);
                if (flg & 8u) {
                    fx = _mm256_fmadd_ps(fx, vsc0, vbs0);
                    fy = _mm256_fmadd_ps(fy, vsc1, vbs1);
                    fz = _mm256_fmadd_ps(fz, vsc2, vbs2);
                    fw = _mm256_fmadd_ps(fw, vsc3, vbs3);
                }
                alignas(32) uint32_t hx[8], hy[8], hz[8], hw[8];
                _mm256_store_si256(reinterpret_cast<__m256i*>(hx), avx_f32_to_f16_spu(fx));
                _mm256_store_si256(reinterpret_cast<__m256i*>(hy), avx_f32_to_f16_spu(fy));
                _mm256_store_si256(reinterpret_cast<__m256i*>(hz), avx_f32_to_f16_spu(fz));
                _mm256_store_si256(reinterpret_cast<__m256i*>(hw), avx_f32_to_f16_spu(fw));
                const uint32_t rem = (v + 8u <= nv) ? 8u : (nv - v);
                if (cnt == 4u) {
                    for (uint32_t l = 0; l < rem; ++l) {
                        uint8_t* p = attr_dst + (v + l) * stride;
                        wr_be16(p + 0, static_cast<uint16_t>(hx[l]));
                        wr_be16(p + 2, static_cast<uint16_t>(hy[l]));
                        wr_be16(p + 4, static_cast<uint16_t>(hz[l]));
                        wr_be16(p + 6, static_cast<uint16_t>(hw[l]));
                    }
                } else if (cnt == 3u) {
                    for (uint32_t l = 0; l < rem; ++l) {
                        uint8_t* p = attr_dst + (v + l) * stride;
                        wr_be16(p + 0, static_cast<uint16_t>(hx[l]));
                        wr_be16(p + 2, static_cast<uint16_t>(hy[l]));
                        wr_be16(p + 4, static_cast<uint16_t>(hz[l]));
                    }
                } else if (cnt == 2u) {
                    for (uint32_t l = 0; l < rem; ++l) {
                        uint8_t* p = attr_dst + (v + l) * stride;
                        wr_be16(p + 0, static_cast<uint16_t>(hx[l]));
                        wr_be16(p + 2, static_cast<uint16_t>(hy[l]));
                    }
                } else {
                    for (uint32_t l = 0; l < rem; ++l) {
                        uint8_t* p = attr_dst + (v + l) * stride;
                        if (cnt > 0u) wr_be16(p + 0, static_cast<uint16_t>(hx[l]));
                    }
                }
            }
            break;
        }
        case 2u: // I16N
        case 3u: { // I16
            const __m256 v_65536 = _mm256_set1_ps(65536.0f);
            for (uint32_t v = 0; v < nv; v += 8u) {
                __m256 fx, fy, fz, fw;
                load_attr8(v, fx, fy, fz, fw);
                fx = _mm256_fmadd_ps(fx, vsc0, vbs0);
                fy = _mm256_fmadd_ps(fy, vsc1, vbs1);
                fz = _mm256_fmadd_ps(fz, vsc2, vbs2);
                fw = _mm256_fmadd_ps(fw, vsc3, vbs3);

                const __m256i ix = _mm256_srai_epi32(avx_cflts_scaled(_mm256_mul_ps(fx, v_65536)), 16);
                const __m256i iy = _mm256_srai_epi32(avx_cflts_scaled(_mm256_mul_ps(fy, v_65536)), 16);
                const __m256i iz = _mm256_srai_epi32(avx_cflts_scaled(_mm256_mul_ps(fz, v_65536)), 16);
                const __m256i iw = _mm256_srai_epi32(avx_cflts_scaled(_mm256_mul_ps(fw, v_65536)), 16);

                alignas(32) int32_t ox[8], oy[8], oz[8], ow[8];
                _mm256_store_si256(reinterpret_cast<__m256i*>(ox), ix);
                _mm256_store_si256(reinterpret_cast<__m256i*>(oy), iy);
                _mm256_store_si256(reinterpret_cast<__m256i*>(oz), iz);
                _mm256_store_si256(reinterpret_cast<__m256i*>(ow), iw);
                const uint32_t rem = (v + 8u <= nv) ? 8u : (nv - v);
                if (cnt == 4u) {
                    for (uint32_t l = 0; l < rem; ++l) {
                        uint8_t* p = attr_dst + (v + l) * stride;
                        wr_be16(p + 0, static_cast<uint16_t>(ox[l]));
                        wr_be16(p + 2, static_cast<uint16_t>(oy[l]));
                        wr_be16(p + 4, static_cast<uint16_t>(oz[l]));
                        wr_be16(p + 6, static_cast<uint16_t>(ow[l]));
                    }
                } else if (cnt == 3u) {
                    for (uint32_t l = 0; l < rem; ++l) {
                        uint8_t* p = attr_dst + (v + l) * stride;
                        wr_be16(p + 0, static_cast<uint16_t>(ox[l]));
                        wr_be16(p + 2, static_cast<uint16_t>(oy[l]));
                        wr_be16(p + 4, static_cast<uint16_t>(oz[l]));
                    }
                } else if (cnt == 2u) {
                    for (uint32_t l = 0; l < rem; ++l) {
                        uint8_t* p = attr_dst + (v + l) * stride;
                        wr_be16(p + 0, static_cast<uint16_t>(ox[l]));
                        wr_be16(p + 2, static_cast<uint16_t>(oy[l]));
                    }
                } else {
                    for (uint32_t l = 0; l < rem; ++l) {
                        uint8_t* p = attr_dst + (v + l) * stride;
                        if (cnt > 0u) wr_be16(p + 0, static_cast<uint16_t>(ox[l]));
                    }
                }
            }
            break;
        }
        case 4u: { // X11Y11Z10N
            const __m256 xsc0 = _mm256_set1_ps(sc[0] * std::bit_cast<float>(0x3F7FE000u));
            const __m256 xsc1 = _mm256_set1_ps(sc[1] * std::bit_cast<float>(0x3F7FE000u));
            const __m256 xsc2 = _mm256_set1_ps(sc[2] * std::bit_cast<float>(0x3F7FC000u));
            const __m256 xbs0 = _mm256_set1_ps(std::fmaf(bs[0], std::bit_cast<float>(0x3F7FE000u), std::bit_cast<float>(0xBA000000u)));
            const __m256 xbs1 = _mm256_set1_ps(std::fmaf(bs[1], std::bit_cast<float>(0x3F7FE000u), std::bit_cast<float>(0xBA000000u)));
            const __m256 xbs2 = _mm256_set1_ps(std::fmaf(bs[2], std::bit_cast<float>(0x3F7FC000u), std::bit_cast<float>(0xBA800000u)));
            const __m256 v_2p31 = _mm256_set1_ps(2147483648.0f);
            const __m256i m_z = _mm256_set1_epi32(static_cast<int32_t>(0xFFC00000u));
            const __m256i m_y = _mm256_set1_epi32(0x003FF800);
            const __m256i m_x = _mm256_set1_epi32(0x000007FF);
            const __m256i bswap_mask = _mm256_setr_epi8(
                3, 2, 1, 0, 7, 6, 5, 4, 11, 10, 9, 8, 15, 14, 13, 12,
                3, 2, 1, 0, 7, 6, 5, 4, 11, 10, 9, 8, 15, 14, 13, 12);

            for (uint32_t v = 0; v < nv; v += 8u) {
                __m256 fx, fy, fz, fw;
                load_attr8(v, fx, fy, fz, fw);
                fx = _mm256_fmadd_ps(fx, xsc0, xbs0);
                fy = _mm256_fmadd_ps(fy, xsc1, xbs1);
                fz = _mm256_fmadd_ps(fz, xsc2, xbs2);

                const __m256i ix = avx_cflts_scaled(_mm256_mul_ps(fx, v_2p31));
                const __m256i iy = avx_cflts_scaled(_mm256_mul_ps(fy, v_2p31));
                const __m256i iz = avx_cflts_scaled(_mm256_mul_ps(fz, v_2p31));

                const __m256i packed = _mm256_or_si256(
                    _mm256_and_si256(iz, m_z),
                    _mm256_or_si256(
                        _mm256_and_si256(_mm256_srli_epi32(iy, 10), m_y),
                        _mm256_and_si256(_mm256_srli_epi32(ix, 21), m_x)));

                alignas(32) uint32_t out_be[8];
                _mm256_store_si256(reinterpret_cast<__m256i*>(out_be), _mm256_shuffle_epi8(packed, bswap_mask));
                const uint32_t rem = (v + 8u <= nv) ? 8u : (nv - v);
                for (uint32_t l = 0; l < rem; ++l) {
                    std::memcpy(attr_dst + (v + l) * stride, &out_be[l], 4);
                }
            }
            break;
        }
        case 5u: // U8N
        case 6u: { // U8
            const __m256 v_zero = _mm256_setzero_ps();
            const __m256 v_255 = _mm256_set1_ps(255.0f);
            for (uint32_t v = 0; v < nv; v += 8u) {
                __m256 fx, fy, fz, fw;
                load_attr8(v, fx, fy, fz, fw);
                fx = _mm256_min_ps(_mm256_max_ps(_mm256_fmadd_ps(fx, vsc0, vbs0), v_zero), v_255);
                fy = _mm256_min_ps(_mm256_max_ps(_mm256_fmadd_ps(fy, vsc1, vbs1), v_zero), v_255);
                fz = _mm256_min_ps(_mm256_max_ps(_mm256_fmadd_ps(fz, vsc2, vbs2), v_zero), v_255);
                fw = _mm256_min_ps(_mm256_max_ps(_mm256_fmadd_ps(fw, vsc3, vbs3), v_zero), v_255);

                alignas(32) uint32_t ux[8], uy[8], uz[8], uw[8];
                _mm256_store_si256(reinterpret_cast<__m256i*>(ux), _mm256_cvttps_epi32(fx));
                _mm256_store_si256(reinterpret_cast<__m256i*>(uy), _mm256_cvttps_epi32(fy));
                _mm256_store_si256(reinterpret_cast<__m256i*>(uz), _mm256_cvttps_epi32(fz));
                _mm256_store_si256(reinterpret_cast<__m256i*>(uw), _mm256_cvttps_epi32(fw));
                const uint32_t rem = (v + 8u <= nv) ? 8u : (nv - v);
                for (uint32_t l = 0; l < rem; ++l) {
                    uint8_t* p = attr_dst + (v + l) * stride;
                    if (cnt > 0u) p[0] = static_cast<uint8_t>(ux[l]);
                    if (cnt > 1u) p[1] = static_cast<uint8_t>(uy[l]);
                    if (cnt > 2u) p[2] = static_cast<uint8_t>(uz[l]);
                    if (cnt > 3u) p[3] = static_cast<uint8_t>(uw[l]);
                }
            }
            break;
        }
        default:
            return EDGE_HLE_ERROR;
        }
    }

    return EDGE_HLE_OK;
}

EdgeJobStatus handle_op0(EdgeHleContext& ctx, EdgeWorkspace* ws, const EdgeHostOps* ops) noexcept {
    if (ctx.stage_used > 0u) {
        uint32_t flushed_ea = 0;
        EdgeJobStatus st = flush_staging(ctx, ws, ops, &flushed_ea);
        if (st != EDGE_HLE_OK) {
            return st;
        }
        resolve_flushed_refs(ctx, flushed_ea);
    }

    if (ctx.is_ring_mode && ctx.jts_tail_ea != 0u) {
        uint8_t tail_buf[16];
        wr_be32(tail_buf + 0,  0x00041D6Cu);
        wr_be32(tail_buf + 4,  ctx.ring_label_ea & 0xFF0u);
        wr_be32(tail_buf + 8,  0x00041D74u);
        wr_be32(tail_buf + 12, ctx.ring_current_ea);
        if (!ops->write_rsx_patch(ops->user, ctx.jts_tail_ea, tail_buf, 16u, true)) {
            return EDGE_HLE_ERROR;
        }
    }

    if (ctx.jts_head_ea != 0u && ctx.jts_head_size > 0u) {
        if (ctx.jts_head_size > 256u) {
            return EDGE_HLE_ERROR;
        }
        uint8_t head_buf[256]{};
        uint32_t p = 0u;
        const uint32_t max_patch_words = ctx.jts_head_size >> 2;
        auto emit_w = [&](uint32_t w) noexcept {
            if (p < max_patch_words) {
                wr_be32(head_buf + p * 4u, w);
                ++p;
            }
        };

        if (ctx.is_ring_mode) {
            emit_w(0x00041710u);
            emit_w(0u);
        }

        for (uint32_t s = 0; s < EDGE_HLE_MAX_STREAMS; ++s) {
            if (!ctx.has_stream[s] || !ctx.vert_flushed[s] || ctx.sd0_size < 4u + s * 2u) {
                continue;
            }
            const uint16_t s_off = rd_be16(ws->sd0 + 2u + s * 2u);
            if (s_off == 0u || static_cast<uint32_t>(s_off) + 4u > ctx.sd0_size) {
                continue;
            }
            const uint16_t n_attr = rd_be16(ws->sd0 + s_off);
            for (uint16_t ai = 0; ai < n_attr; ++ai) {
                const uint32_t w = rd_be32(ws->sd0 + s_off + 4u + ai * 4u);
                const uint8_t aid = static_cast<uint8_t>((w >> 24) & 0xFFu);
                const uint32_t attr_off = w & 0xFFu;
                if (aid == 0u) {
                    continue;
                }
                for (uint32_t slot = 0; slot < 16u; ++slot) {
                    if (ctx.rsx_attr_slot_ids[slot] == aid) {
                        emit_w(0x00041680u + slot * 4u);
                        emit_w((ctx.vert_ea[s] - ctx.rsx_base_ea) + attr_off);
                        break;
                    }
                }
            }
        }

        if (ctx.has_op39) {
            const uint32_t idx_rsx_off = ctx.idx_ea - ctx.rsx_base_ea;
            emit_w(0x0004181Cu);
            emit_w(idx_rsx_off & 0x7FFFFFFFu);
            emit_w(0x00041820u);
            emit_w(0x10u | (idx_rsx_off >> 31));
        }

        const uint32_t draw_idx = (ctx.num_idx_out > ctx.seam_idx) ? (ctx.num_idx_out - ctx.seam_idx) : 0u;
        if (ctx.has_op39 && draw_idx > 0u && p + 6u <= max_patch_words) {
            emit_w(0x00041808u);
            emit_w(5u);

            uint32_t start = 0u;
            uint32_t rem = draw_idx;
            while (rem > 0u) {
                if (p + 3u >= max_patch_words) {
                    break;
                }
                const uint32_t addr = ctx.jts_head_ea + p * 4u;
                const uint32_t room = ((addr + 128u) & ~127u) - addr - 4u;
                if (room < 4u) {
                    if (p + 5u <= max_patch_words) {
                        emit_w(0u);
                        continue;
                    }
                    break;
                }
                const uint32_t max_words = room >> 2;
                const uint32_t need_words = (rem + 255u) >> 8;
                uint32_t nwords = std::min({need_words, max_words, max_patch_words - p - 3u});
                while (nwords > 0u) {
                    const uint32_t p_after = p + 1u + nwords;
                    const uint32_t close_words = (((ctx.jts_head_ea + p_after * 4u) & 124u) == 124u) ? 3u : 2u;
                    if (p_after + close_words <= max_patch_words) {
                        break;
                    }
                    --nwords;
                }
                if (nwords == 0u) {
                    break;
                }
                emit_w(0x40001824u | (nwords << 18));
                for (uint32_t wi = 0; wi < nwords; ++wi) {
                    const uint32_t chunk = (rem > 256u) ? 256u : rem;
                    emit_w(((chunk - 1u) << 24) | (start & 0x00FFFFFFu));
                    start += chunk;
                    rem -= chunk;
                }
            }

            if (((ctx.jts_head_ea + p * 4u) & 124u) == 124u) {
                emit_w(0u);
            }
            emit_w(0x00041808u);
            emit_w(0u);
        }

        if (!ops->write_rsx_patch(ops->user, ctx.jts_head_ea, head_buf, ctx.jts_head_size, false)) {
            return EDGE_HLE_ERROR;
        }
    }

    return EDGE_HLE_OK;
}

} // namespace

uint64_t edge_hle_scan_opcode_mask(const uint8_t* input_buf, uint32_t input_size) {
    if (!input_buf || input_size < 4u) {
        return 0ULL;
    }
    const uint32_t bc_end_raw = rd_be16(input_buf);
    const uint32_t limit = (bc_end_raw >= 4u && bc_end_raw <= input_size) ? bc_end_raw : input_size;

    uint64_t mask = 0ULL;
    uint32_t pos = 2u;
    while (pos + 2u <= limit) {
        const uint8_t op = input_buf[pos];
        if (op >= EDGE_HLE_NUM_OPCODES) {
            mask |= (1ULL << 63);
            break;
        }
        const uint32_t len_bytes = static_cast<uint32_t>(kOpcodeLenHw[op]) * 2u;
        mask |= (1ULL << op);
        if (len_bytes == 0u || pos + len_bytes > limit) {
            if (len_bytes == 0u) {
                break;
            }
            mask |= (1ULL << 63);
            break;
        }
        pos += len_bytes;
        if (op == 0u) {
            break;
        }
    }
    return mask;
}

bool edge_hle_can_handle(uint64_t opcode_mask) {
    return (opcode_mask != 0ULL) && ((opcode_mask & ~EDGE_HLE_PHASE3_OPCODE_MASK) == 0ULL);
}

/* Zero-readback GPU Edge Geometry fast path for eligible rigid jobs. */
constexpr uint64_t kGpuEdgeAllowedMask =
    (1ULL << 0)  | (1ULL << 4)  | (1ULL << 5)  | (1ULL << 7)  |
    (1ULL << 8)  | (1ULL << 9)  | (1ULL << 10) | (1ULL << 12) |
    (1ULL << 14) | (1ULL << 15) | (1ULL << 19) | (1ULL << 31) |
    (1ULL << 37) | (1ULL << 38) | (1ULL << 39) | (1ULL << 42);
constexpr uint64_t kGpuEdgeRequiredMask =
    (1ULL << 0)  | (1ULL << 4)  | (1ULL << 7)  | (1ULL << 8)  |
    (1ULL << 12) | (1ULL << 39) | (1ULL << 42);

static std::atomic<uint64_t> g_aabb_no_cull{0};
static std::atomic<uint64_t> g_aabb_no_pos{0};
static std::atomic<uint64_t> g_aabb_op9_ok{0};
static std::atomic<uint64_t> g_aabb_op9_skip{0};
static std::atomic<uint64_t> g_aabb_bad_q{0};
static std::atomic<uint64_t> g_aabb_straddle_w{0};
static std::atomic<uint64_t> g_aabb_inside{0};
static std::atomic<uint64_t> g_aabb_cul_tris0{0};
static std::atomic<uint64_t> g_aabb_cul_w{0};
static std::atomic<uint64_t> g_aabb_cul_z{0};
static std::atomic<uint64_t> g_aabb_cul_xy{0};
static std::atomic<uint32_t> g_aabb_sample_logs{0};

static bool gpu_edge_aabb_enabled() noexcept {
    static int v = -1;
    if (v < 0) {
        const char* e = std::getenv("EDGE_GPU_AABB");
        v = (e && e[0] == '0' && e[1] == '\0') ? 0 : 1;
    }
    return v != 0;
}

static bool gpu_edge_skin_enabled() noexcept {
    static int v = -1;
    if (v < 0) {
        const char* e = std::getenv("EDGE_GPU_SKIN");
        v = (e && e[0] == '0' && e[1] == '\0') ? 0 : 1;
    }
    return v != 0;
}

static bool gpu_edge_aabb_stats_enabled() noexcept {
    static int v = -1;
    if (v < 0) {
        const char* e = std::getenv("EDGE_HLE_STATS");
        v = (e && e[0] != '\0' && !(e[0] == '0' && e[1] == '\0')) ? 1 : 0;
    }
    return v != 0;
}

static bool edge_aabb_frustum_culled(const EdgeGpuJobDesc& desc, bool no_clip,
                                     const uint8_t* pos_op9_ptr, bool log_samples) noexcept {
    if (desc.has_cull == 0u) {
        g_aabb_no_cull.fetch_add(1, std::memory_order_relaxed);
        return false;
    }
    if (desc.pos_in_idx == 0xFFFFFFFFu) {
        g_aabb_no_pos.fetch_add(1, std::memory_order_relaxed);
        return false;
    }
    const EdgeGpuInAttrDesc& ia = desc.in_attrs[desc.pos_in_idx];

    float pmin[3]{}, pmax[3]{};
    auto log_sample = [&](const char* reason, float min_tw, float max_tw) noexcept {
        if (!log_samples) return;
        const uint32_t n = g_aabb_sample_logs.fetch_add(1, std::memory_order_relaxed);
        if (n < 8u) {
            std::fprintf(stderr,
                "[edge-aabb-sample] reason=%s op10=%u fmt=%u nv=%u nt=%u bits=(%u,%u,%u) ib=(0x%X,0x%X,0x%X) "
                "sc=(%.3g,%.3g,%.3g) ofs=(%.3g,%.3g,%.3g) pmin=(%.2f,%.2f,%.2f) pmax=(%.2f,%.2f,%.2f) "
                "tw=[%.2f,%.2f] sw=%.0f sh=%.0f no_clip=%u\n",
                reason, ia.is_op10, ia.op9_fmt, desc.num_verts, desc.num_tris,
                ia.bits[0], ia.bits[1], ia.bits[2],
                ia.ibias[0], ia.ibias[1], ia.ibias[2],
                ia.scale[0], ia.scale[1], ia.scale[2],
                ia.offset[0], ia.offset[1], ia.offset[2],
                pmin[0], pmin[1], pmin[2], pmax[0], pmax[1], pmax[2],
                min_tw, max_tw, desc.sw, desc.sh, no_clip ? 1u : 0u);
        }
    };

    if (ia.is_op10 != 0u) {
        for (int k = 0; k < 3; ++k) {
            if (ia.bits[k] > 21u) {
                g_aabb_bad_q.fetch_add(1, std::memory_order_relaxed);
                log_sample("bad_bits", 0.0f, 0.0f);
                return false;
            }
            const uint32_t max_ri = (ia.stride_bits == 0u || ia.bits[k] == 0u) ? 0u : ((1u << ia.bits[k]) - 1u);
            const uint32_t fi_lo = 0x3F800000u + ia.ibias[k];
            const uint32_t fi_hi = (0x3F800000u | (max_ri << 2)) + ia.ibias[k];
            if (fi_lo > fi_hi || ((fi_lo ^ fi_hi) & 0x80000000u) != 0u ||
                (fi_lo & 0x7F800000u) >= 0x7F800000u || (fi_hi & 0x7F800000u) >= 0x7F800000u) {
                g_aabb_bad_q.fetch_add(1, std::memory_order_relaxed);
                log_sample("bad_q", 0.0f, 0.0f);
                return false;
            }
            const float f0 = std::bit_cast<float>(fi_lo);
            const float f1 = std::bit_cast<float>(fi_hi);
            const float a = std::fmaf(f0, ia.scale[k], ia.offset[k]);
            const float b = std::fmaf(f1, ia.scale[k], ia.offset[k]);
            if (!std::isfinite(a) || !std::isfinite(b)) {
                g_aabb_bad_q.fetch_add(1, std::memory_order_relaxed);
                log_sample("nonfinite_q", 0.0f, 0.0f);
                return false;
            }
            pmin[k] = std::min(a, b);
            pmax[k] = std::max(a, b);
        }
    } else {
        if (!pos_op9_ptr || ia.op9_cnt < 3u || desc.num_verts == 0u || desc.num_verts > 1024u ||
            (ia.op9_fmt != 0u && ia.op9_fmt != 1u && ia.op9_fmt != 2u && ia.op9_fmt != 3u)) {
            g_aabb_op9_skip.fetch_add(1, std::memory_order_relaxed);
            log_sample("op9_skip", 0.0f, 0.0f);
            return false;
        }
        pmin[0] = pmin[1] = pmin[2] = FLT_MAX;
        pmax[0] = pmax[1] = pmax[2] = -FLT_MAX;
        for (uint32_t v = 0; v < desc.num_verts; ++v) {
            const uint8_t* p = pos_op9_ptr + v * ia.op9_stride + ia.op9_off;
            float xyz[3];
            for (int k = 0; k < 3; ++k) {
                switch (ia.op9_fmt) {
                case 0u: xyz[k] = rd_be_f32(p + k * 4u); break;
                case 1u: xyz[k] = f16_to_f32(rd_be16(p + k * 2u)); break;
                case 2u: xyz[k] = static_cast<float>(static_cast<int16_t>(rd_be16(p + k * 2u))) / 32767.0f; break;
                default: xyz[k] = static_cast<float>(static_cast<int16_t>(rd_be16(p + k * 2u))); break;
                }
                if (xyz[k] < pmin[k]) pmin[k] = xyz[k];
                if (xyz[k] > pmax[k]) pmax[k] = xyz[k];
            }
        }
        for (int k = 0; k < 3; ++k) {
            if (!std::isfinite(pmin[k]) || !std::isfinite(pmax[k])) {
                g_aabb_op9_skip.fetch_add(1, std::memory_order_relaxed);
                log_sample("op9_nonfinite", 0.0f, 0.0f);
                return false;
            }
        }
        g_aabb_op9_ok.fetch_add(1, std::memory_order_relaxed);
    }

    auto min_dot = [&](float a, float b, float c, float d) noexcept -> float {
        return d + (a >= 0.0f ? a * pmin[0] : a * pmax[0])
                 + (b >= 0.0f ? b * pmin[1] : b * pmax[1])
                 + (c >= 0.0f ? c * pmin[2] : c * pmax[2]);
    };
    auto max_dot = [&](float a, float b, float c, float d) noexcept -> float {
        return d + (a >= 0.0f ? a * pmax[0] : a * pmin[0])
                 + (b >= 0.0f ? b * pmax[1] : b * pmin[1])
                 + (c >= 0.0f ? c * pmax[2] : c * pmin[2]);
    };

    const float* r0 = desc.r0;
    const float* r1 = desc.r1;
    const float* r2 = desc.r2;
    const float* r3 = desc.r3;

    /* 1. Behind camera (tw < 0 for entire AABB). */
    const float max_tw = max_dot(r3[0], r3[1], r3[2], r3[3]);
    const float min_tw = min_dot(r3[0], r3[1], r3[2], r3[3]);
    if (max_tw < -1e-4f) {
        g_aabb_cul_w.fetch_add(1, std::memory_order_relaxed);
        return true;
    }

    /* 2. Near/Far Z clip (only when !no_clip). */
    if (!no_clip) {
        if (min_dot(r2[0] - r3[0], r2[1] - r3[1], r2[2] - r3[2], r2[3] - r3[3]) > 1e-4f &&
            min_dot(r2[0] + r3[0], r2[1] + r3[1], r2[2] + r3[2], r2[3] + r3[3]) > 1e-4f) {
            g_aabb_cul_z.fetch_add(1, std::memory_order_relaxed);
            return true;
        }
        if (max_dot(r2[0] + r3[0], r2[1] + r3[1], r2[2] + r3[2], r2[3] + r3[3]) < -1e-4f &&
            max_dot(r2[0] - r3[0], r2[1] - r3[1], r2[2] - r3[2], r2[3] - r3[3]) < -1e-4f) {
            g_aabb_cul_z.fetch_add(1, std::memory_order_relaxed);
            return true;
        }
    }

    /* 3. Screen-space X/Y frustum (only when entire AABB is strictly in front of camera). */
    if (min_tw > 1e-4f && desc.sw > 0.0f && desc.sh > 0.0f) {
        /* Left: sx < -1.0f => tx + tw < 0 */
        if (max_dot(r0[0] + r3[0], r0[1] + r3[1], r0[2] + r3[2], r0[3] + r3[3]) < 0.0f) {
            g_aabb_cul_xy.fetch_add(1, std::memory_order_relaxed);
            return true;
        }
        /* Right: sx > sw + 1.0f => tx - (sw + 1.0f) * tw > 0 */
        const float kx = desc.sw + 1.0f;
        if (min_dot(r0[0] - kx * r3[0], r0[1] - kx * r3[1], r0[2] - kx * r3[2], r0[3] - kx * r3[3]) > 0.0f) {
            g_aabb_cul_xy.fetch_add(1, std::memory_order_relaxed);
            return true;
        }
        /* Top: sy < -1.0f => ty + tw < 0 */
        if (max_dot(r1[0] + r3[0], r1[1] + r3[1], r1[2] + r3[2], r1[3] + r3[3]) < 0.0f) {
            g_aabb_cul_xy.fetch_add(1, std::memory_order_relaxed);
            return true;
        }
        /* Bottom: sy > sh + 1.0f => ty - (sh + 1.0f) * tw > 0 */
        const float ky = desc.sh + 1.0f;
        if (min_dot(r1[0] - ky * r3[0], r1[1] - ky * r3[1], r1[2] - ky * r3[2], r1[3] - ky * r3[3]) > 0.0f) {
            g_aabb_cul_xy.fetch_add(1, std::memory_order_relaxed);
            return true;
        }
    }

    if (min_tw <= 1e-4f) {
        g_aabb_straddle_w.fetch_add(1, std::memory_order_relaxed);
        log_sample("strad_w", min_tw, max_tw);
    } else {
        g_aabb_inside.fetch_add(1, std::memory_order_relaxed);
        log_sample("inside", min_tw, max_tw);
    }
    return false;
}

bool try_run_gpu_edge_job(const EdgeJobInput* job, const EdgeHostOps* ops,
                          EdgeWorkspace* ws, uint64_t mask,
                          EdgeJobResult* out_res) noexcept {
    const uint64_t allowed_mask = gpu_edge_skin_enabled() ? (EDGE_HLE_PHASE3_OPCODE_MASK & ~(1ULL << 34)) : kGpuEdgeAllowedMask;
    if ((mask & ~allowed_mask) != 0ULL) return false;
    if ((mask & kGpuEdgeRequiredMask) != kGpuEdgeRequiredMask) return false;
    if (!rsx_d3d12_edge_gpu_is_ready()) return false;

    const uint32_t bc_end_raw = rd_be16(job->input_buf);
    const uint32_t main_limit = (bc_end_raw >= 4u && bc_end_raw <= job->input_size) ? bc_end_raw : job->input_size;

    EdgeGpuJobDesc desc{};
    desc.pos_in_idx = 0xFFFFFFFFu;
    desc.norm_in_idx = 0xFFFFFFFFu;
    desc.tan_in_idx = 0xFFFFFFFFu;
    EdgeGpuChunk chunks[EDGE_GPU_MAX_CHUNKS]{};
    uint32_t nchunks = 0u;
    uint32_t packed_off = 0u;
    uint8_t  in_aid[EDGE_GPU_MAX_IN_ATTRS]{};
    uint32_t num_in = 0u;
    uint32_t num_out = 0u;

    uint8_t* const stage_buf = ws->uniform_pool;
    constexpr uint32_t stage_cap = static_cast<uint32_t>(sizeof(ws->uniform_pool));
    uint32_t stage_used = 0u;
    auto stage_alloc = [&](uint32_t bytes, uint32_t align) noexcept -> uint32_t {
        const uint32_t mask_a = align - 1u;
        const uint32_t off = (stage_used + mask_a) & ~mask_a;
        if (off + bytes > stage_cap) return 0xFFFFFFFFu;
        stage_used = off + bytes;
        return off;
    };

    uint32_t ring_or_shared_ea = 0u, rsx_base_ea = 0u, vis_check_ea = 0u;
    uint32_t jts_head_ea = 0u, jts_head_size = 0u, jts_tail_ea = 0u;
    uint8_t  rsx_slot_ids[16]{};
    bool     is_ring_mode = false;
    uint32_t ring_start_ea = 0u, ring_end_ea = 0u, ring_current_ea = 0u, ring_label_ea = 0u;
    bool     has_op4 = false, has_op7 = false, has_op8 = false, has_op12 = false;
    bool     has_vp = false, has_local_mat = false, op5_disable_bf = false;
    bool     has_cull_op = false, has_op31 = false, has_op46 = false;
    bool     seen_skin = false, seen_op42 = false;
    bool     has_morph_targets = false;
    uint32_t morph_target_count = 0u;
    float    morph_weight = 1.0f;
    const uint8_t* morph_data = nullptr;
    uint32_t lod_start_vert = 0u, lod_morph_count = 0u;
    uint8_t  cull_mode = 0u, front_face = 0u, no_clip = 0u;
    uint16_t s_left = 0u, s_right = 0u, s_top = 0u, s_bot = 0u;
    float    mvp[16]{}, vpt[4]{}, local_mat[16]{};
    uint32_t sd0_size = 0u, sd1_size = 0u;
    uint32_t num_verts = 0u, num_tris = 0u;
    uint32_t stream_map[8];
    for (int i = 0; i < 8; ++i) stream_map[i] = 0xFFFFFFFFu;
    uint32_t num_streams = 0u;
    uint32_t vb_cursor = 0u;
    uint32_t op_count = 0u;
    bool     op42_streams[8]{};
    const uint8_t* pos_op9_ptr = nullptr;

    /* Blendshape state (op26..op29) */
    bool     has_blend_buf = false;
    uint32_t bs_sd_size = 0u;
    uint32_t cur_bs_runs_off = 0u;
    uint32_t cur_bs_num_runs = 0u;
    uint32_t cur_bs_vert_count = 0u;
    EdgeGpuBsOpDesc bs_ops[EDGE_GPU_MAX_BS_OPS]{};
    uint32_t num_bs_ops = 0u;
    uint32_t bs_attr_mask = 0u;
    auto ensure_gpu_blend_buf = [&]() noexcept {
        if (!has_blend_buf) {
            const uint32_t init_copy = std::min(job->input_size, EDGE_HLE_BLEND_BUF_SIZE);
            std::memcpy(ws->blend_buf, job->input_buf, init_copy);
            if (init_copy < sizeof(ws->blend_buf)) {
                std::memset(ws->blend_buf + init_copy, 0, sizeof(ws->blend_buf) - init_copy);
            }
            has_blend_buf = true;
        }
    };

    /* Skinning state (op24, op25, op33) */
    bool           has_skin_streams = false;
    bool           skin_is_dq = false;
    const uint8_t* skin_s0_ptr = nullptr;
    uint32_t       skin_s0_sz = 0u;
    const uint8_t* skin_s1_ptr = nullptr;
    uint32_t       skin_s1_sz = 0u, skin_s1_cnt = 0u;
    const uint8_t* skin_s2_ptr = nullptr;
    uint32_t       skin_s2_sz = 0u, skin_s2_cnt = 0u;
    const uint8_t* skin_s3_ptr = nullptr;
    uint32_t       skin_s3_cnt = 0u;
    uint32_t       skin_mat_count = 0u;

    /* Bytecode subroutine state (op1, op2, op3) */
    bool     in_blend = false;
    uint32_t call_depth = 0u;
    uint32_t ret_pos[2]{};
    bool     ret_in_blend[2]{};
    uint32_t pos = 2u;
    bool     done_scan = false;

    while (!done_scan && op_count < 4096u) {
        const uint8_t* cur_buf = in_blend ? ws->blend_buf : job->input_buf;
        const uint32_t cur_limit = in_blend ? EDGE_HLE_BLEND_BUF_SIZE : main_limit;
        if (pos + 2u > cur_limit) break;
        const uint8_t* cmd = cur_buf + pos;
        const uint8_t op = cmd[0];
        if (op >= EDGE_HLE_NUM_OPCODES || kOpcodeLenHw[op] == 0u) return false;
        const uint32_t len_bytes = static_cast<uint32_t>(kOpcodeLenHw[op]) * 2u;
        if (pos + len_bytes > cur_limit) return false;
        pos += len_bytes;
        ++op_count;

        // The shader applies the LOD morph after decode, blend and skin.
        // Later attribute changes would require another execution order.
        if (desc.morph_range && op != 0 && op != 31 && op != 37 && op != 38 &&
            op != 39 && op != 42 && op != 45 && op != 46) return false;
        switch (op) {
        case 1u:
            ensure_gpu_blend_buf();
            pos = rd_be16(cmd + 2);
            in_blend = true;
            break;
        case 2u:
            if (call_depth >= 2u) return false;
            ensure_gpu_blend_buf();
            ret_pos[call_depth] = pos;
            ret_in_blend[call_depth] = in_blend;
            ++call_depth;
            pos = rd_be16(cmd + 2);
            in_blend = true;
            break;
        case 3u:
            if (call_depth == 0u) return false;
            --call_depth;
            pos = ret_pos[call_depth];
            in_blend = ret_in_blend[call_depth];
            break;
        case 4u: {
            const uint32_t off = rd_be16(cmd + 2);
            if (off + 144u > job->input_size) return false;
            const uint8_t* oi = job->input_buf + off;
            std::memcpy(rsx_slot_ids, oi + 0x00, 16);
            ring_or_shared_ea = rd_be32(oi + 0x10);
            rsx_base_ea = rd_be32(oi + 0x14);
            vis_check_ea = rd_be32(oi + 0x18);
            jts_head_ea = rd_be32(oi + 0x20);
            jts_head_size = rd_be32(oi + 0x24);
            jts_tail_ea = rd_be32(oi + 0x28);
            is_ring_mode = (jts_tail_ea != 0u);
            if (jts_head_ea == 0u || jts_head_size < 16u || jts_head_size > 256u) return false;
            if (is_ring_mode) {
                uint8_t ring_be[16]{};
                if (!ops->read_ea(ops->user, ring_or_shared_ea + job->spu_id * 16u, ring_be, 16u))
                    return false;
                ring_start_ea   = rd_be32(ring_be + 0);
                ring_end_ea     = rd_be32(ring_be + 4);
                ring_current_ea = rd_be32(ring_be + 8);
                ring_label_ea   = rd_be32(ring_be + 12);
                note_edge_ring_label(ring_label_ea);
            }
            if (vis_check_ea != 0u) {
                uint8_t vis_be[4]{};
                if (!ops->read_ea(ops->user, vis_check_ea, vis_be, 4u)) return false;
                const uint32_t vis_val = rd_be32(vis_be);
                if (vis_val == 0xFFFFFFFFu) {
                    out_res->status = EDGE_HLE_UNSUPPORTED_OPCODE;
                    out_res->op_mask = mask;
                    out_res->err_op = 4u;
                    return true;
                }
                if (vis_val == 0u) {
                    const uint8_t zeros[4]{};
                    ops->write_rsx_patch(ops->user, jts_head_ea, zeros, 4u, false);
                    out_res->status = EDGE_HLE_OCCLUDED;
                    out_res->op_mask = mask;
                    return true;
                }
            }
            has_op4 = true;
            break;
        }
        case 5u: {
            const uint16_t off = rd_be16(cmd + 2);
            if (off >= job->input_size) return false;
            op5_disable_bf = (job->input_buf[off] != 0u);
            break;
        }
        case 7u: {
            const uint16_t data_off = rd_be16(cmd + 2);
            const uint16_t lod_idx  = rd_be16(cmd + 4);
            const uint32_t entry_off = static_cast<uint32_t>(data_off) + static_cast<uint32_t>(lod_idx) * 8u;
            if (entry_off + 8u > job->input_size) return false;
            const uint8_t* entry = job->input_buf + entry_off;
            lod_start_vert = rd_be16(entry + 0);
            lod_morph_count = rd_be16(entry + 2);
            num_verts = lod_start_vert + lod_morph_count;
            if (num_verts == 0u || num_verts > EDGE_HLE_MAX_VERTS) return false;
            has_op7 = true;
            break;
        }
        case 8u: {
            const uint16_t sd0_off = rd_be16(cmd + 2);
            const uint16_t sd1_off = rd_be16(cmd + 4);
            if (sd0_off + 2u > job->input_size) return false;
            sd0_size = rd_be16(job->input_buf + sd0_off);
            if (sd0_size > sizeof(ws->sd0) || sd0_off + sd0_size > job->input_size) return false;
            std::memcpy(ws->sd0, job->input_buf + sd0_off, sd0_size);
            if (sd0_size < sizeof(ws->sd0)) std::memset(ws->sd0 + sd0_size, 0, sizeof(ws->sd0) - sd0_size);
            if (sd1_off == 0u) {
                sd1_size = 0u;
                std::memset(ws->sd1, 0, sizeof(ws->sd1));
            } else {
                if (sd1_off + 2u > job->input_size) return false;
                sd1_size = rd_be16(job->input_buf + sd1_off);
                if (sd1_size > sizeof(ws->sd1) || sd1_off + sd1_size > job->input_size) return false;
                std::memcpy(ws->sd1, job->input_buf + sd1_off, sd1_size);
                if (sd1_size < sizeof(ws->sd1)) std::memset(ws->sd1 + sd1_size, 0, sizeof(ws->sd1) - sd1_size);
            }
            has_op8 = true;
            break;
        }
        case 9u: {
            if (!has_op7 || !has_op8) return false;
            const uint32_t s = static_cast<uint32_t>(cmd[1] >> 3) & 7u;
            const uint32_t src_off = rd_be16(cmd + 2);
            const uint16_t attr_mask = rd_be16(cmd + 4);
            if (4u + s * 2u > sd0_size) return false;
            const uint16_t s_off = rd_be16(ws->sd0 + 2u + s * 2u);
            if (static_cast<uint32_t>(s_off) + 4u > sd0_size) return false;
            const uint16_t n_attr = rd_be16(ws->sd0 + s_off);
            const uint16_t stride = rd_be16(ws->sd0 + s_off + 2u);
            if (static_cast<uint32_t>(s_off) + 4u + static_cast<uint32_t>(n_attr) * 4u > sd0_size) return false;
            const uint32_t raw_bytes = num_verts * static_cast<uint32_t>(stride);
            if (src_off + raw_bytes > job->input_size || nchunks >= EDGE_GPU_MAX_CHUNKS) return false;
            const uint32_t chunk_off = packed_off;
            chunks[nchunks++] = EdgeGpuChunk{job->input_buf + src_off, raw_bytes};
            packed_off += (raw_bytes + 3u) & ~3u;
            for (uint16_t ai = 0; ai < n_attr; ++ai) {
                if ((attr_mask & (1u << ai)) == 0u) continue;
                if (num_in >= EDGE_GPU_MAX_IN_ATTRS) return false;
                const uint32_t w = rd_be32(ws->sd0 + s_off + 4u + ai * 4u);
                const uint8_t aid = static_cast<uint8_t>((w >> 24) & 0xFFu);
                const uint8_t fmt = static_cast<uint8_t>((w >> 20) & 0xFu);
                const uint8_t cnt = static_cast<uint8_t>((w >> 16) & 0xFu);
                if (fmt != 0u && fmt != 1u && fmt != 2u && fmt != 3u && fmt != 5u && fmt != 6u) return false;
                EdgeGpuInAttrDesc& ia = desc.in_attrs[num_in];
                ia.is_op10 = 0u;
                ia.op9_fmt = fmt;
                ia.op9_cnt = cnt;
                ia.op9_stride = stride;
                ia.op9_off = w & 0xFFu;
                ia.src_off = chunk_off;
                in_aid[num_in] = aid;
                if (aid == 1u) { desc.pos_in_idx = num_in; pos_op9_ptr = job->input_buf + src_off; }
                else if (aid == 2u) { desc.norm_in_idx = num_in; }
                else if (aid == 3u) { desc.tan_in_idx = num_in; }
                num_in++;
            }
            break;
        }
        case 10u: {
            if (!has_op7 || !has_op8) return false;
            const uint32_t aidx = static_cast<uint32_t>(cmd[1] >> 4) & 0xFu;
            const uint32_t src_off = rd_be16(cmd + 2);
            const uint32_t desc_off = 8u + aidx * 8u;
            if (desc_off + 8u > sd1_size || src_off > job->input_size) return false;
            if (num_in >= EDGE_GPU_MAX_IN_ATTRS || nchunks >= EDGE_GPU_MAX_CHUNKS) return false;
            const uint8_t* ad = ws->sd1 + desc_off;
            const uint8_t aid = ad[0];
            const uint8_t flags = static_cast<uint8_t>(ad[1] >> 4);
            const uint8_t cnt = static_cast<uint8_t>(ad[1] & 0xFu);
            const uint16_t qoff = rd_be16(ad + 2);
            const uint8_t* qsrc = (flags & 4u) ? ws->sd1 : ws->sd0;
            const uint32_t qlim = (flags & 4u) ? sizeof(ws->sd1) : sizeof(ws->sd0);
            if (static_cast<uint32_t>(qoff) + ((flags & 2u) ? (cnt * 8u + 16u) : (cnt * 4u + 16u)) > qlim) return false;
            const uint8_t* qb = qsrc + qoff;
            EdgeGpuInAttrDesc& ia = desc.in_attrs[num_in];
            ia.is_op10 = 1u;
            for (int k = 0; k < 4; ++k) {
                ia.bits[k]   = ad[4 + k];
                ia.scale[k]  = rd_be_f32(qb + k * 4);
                ia.offset[k] = rd_be_f32(qb + cnt * 4u + k * 4);
                ia.ibias[k]  = (flags & 2u) ? rd_be32(qb + cnt * 8u + k * 4) : 0u;
            }
            ia.stride_bits = ia.bits[0] + ia.bits[1] + ia.bits[2] + ia.bits[3];
            const uint32_t raw_bytes = (num_verts * ia.stride_bits + 7u) >> 3;
            if (raw_bytes > 0u) {
                if (src_off + raw_bytes > job->input_size) return false;
                ia.src_off = packed_off;
                chunks[nchunks++] = EdgeGpuChunk{job->input_buf + src_off, raw_bytes};
                packed_off += (raw_bytes + 3u) & ~3u;
            } else {
                ia.src_off = 0u;
            }
            in_aid[num_in] = aid;
            if (aid == 1u) desc.pos_in_idx = num_in;
            else if (aid == 2u) desc.norm_in_idx = num_in;
            else if (aid == 3u) desc.tan_in_idx = num_in;
            num_in++;
            break;
        }
        case 12u: {
            const uint8_t mode = static_cast<uint8_t>(cmd[1] & 0xFu);
            const uint16_t src_off = rd_be16(cmd + 2);
            const uint16_t nt = rd_be16(cmd + 4);
            const uint16_t extra = rd_be16(cmd + 6);
            if (mode != 0u || extra > nt || nt > 16384u || src_off > job->input_size) return false;
            const uint32_t draw_nt = static_cast<uint32_t>(nt) - static_cast<uint32_t>(extra);
            if (nt > 0u) {
                const uint32_t ib_bytes = static_cast<uint32_t>(nt) * 6u;
                if (src_off + ib_bytes > job->input_size || nchunks >= EDGE_GPU_MAX_CHUNKS) return false;
                desc.idx_src_off = packed_off;
                chunks[nchunks++] = EdgeGpuChunk{job->input_buf + src_off, ib_bytes};
                packed_off += (ib_bytes + 3u) & ~3u;
            }
            num_tris = draw_nt;
            has_op12 = true;
            break;
        }
        case 14u: {
            const uint16_t vp_off = rd_be16(cmd + 2);
            if (static_cast<uint32_t>(vp_off) + 0x60u > job->input_size) return false;
            const uint8_t* vp = job->input_buf + vp_off;
            cull_mode = vp[0]; front_face = vp[1]; no_clip = vp[2];
            s_left = rd_be16(vp + 8); s_right = rd_be16(vp + 10);
            s_top = rd_be16(vp + 12); s_bot = rd_be16(vp + 14);
            for (int i = 0; i < 16; ++i) mvp[i] = rd_be_f32(vp + 16 + i * 4);
            for (int i = 0; i < 4; ++i)  vpt[i] = rd_be_f32(vp + 0x50 + i * 4);
            has_vp = true;
            break;
        }
        case 15u: {
            const uint16_t off = rd_be16(cmd + 2);
            if (static_cast<uint32_t>(off) + 64u > job->input_size) return false;
            for (int i = 0; i < 16; ++i) local_mat[i] = rd_be_f32(job->input_buf + off + i * 4);
            has_local_mat = true;
            break;
        }
        case 19u: {
            const uint16_t off = rd_be16(cmd + 2);
            if (static_cast<uint32_t>(off) + 4u <= job->input_size) {
                morph_weight = rd_be_f32(job->input_buf + off);
            }
            break;
        }
        case 20u: {
            const uint16_t src_off = rd_be16(cmd + 2);
            const uint16_t cnt = rd_be16(cmd + 4);
            if (cnt > EDGE_HLE_MAX_VERTS ||
                static_cast<uint32_t>(src_off) + static_cast<uint32_t>(cnt) * 2u > job->input_size)
                return false;
            has_morph_targets = true;
            morph_target_count = cnt;
            morph_data = job->input_buf + src_off;
            break;
        }
        case 24u: {
            const uint16_t off0 = rd_be16(cmd + 2);
            const uint16_t sz0 = rd_be16(cmd + 4);
            const uint16_t off1 = rd_be16(cmd + 6);
            const uint16_t sz1 = rd_be16(cmd + 8);
            const uint16_t off2 = rd_be16(cmd + 10);
            const uint16_t sz2 = rd_be16(cmd + 12);
            const uint16_t off3 = rd_be16(cmd + 14);
            const uint16_t off3b = rd_be16(cmd + 16);
            const uint16_t sz3 = rd_be16(cmd + 18);
            if (off3b != 0u ||
                static_cast<uint32_t>(off0) + sz0 > job->input_size ||
                static_cast<uint32_t>(off1) + sz1 > job->input_size ||
                static_cast<uint32_t>(off2) + sz2 > job->input_size ||
                static_cast<uint32_t>(off3) + sz3 > job->input_size ||
                static_cast<uint32_t>(sz0) + 1u > EDGE_HLE_MAX_SKIN_STREAM_BYTES ||
                (sz1 >> 1) > EDGE_HLE_MAX_SKIN_STREAM_BYTES ||
                (sz2 >> 1) > EDGE_HLE_MAX_SKIN_STREAM_BYTES ||
                sz3 > EDGE_HLE_MAX_SKIN_S3_FLOATS)
                return false;
            skin_s0_ptr = job->input_buf + off0;
            skin_s0_sz  = sz0;
            skin_s1_ptr = job->input_buf + off1;
            skin_s1_sz  = sz1;
            skin_s1_cnt = sz1 >> 1;
            skin_s2_ptr = job->input_buf + off2;
            skin_s2_sz  = sz2;
            skin_s2_cnt = sz2 >> 1;
            skin_s3_ptr = job->input_buf + off3;
            skin_s3_cnt = sz3;
            has_skin_streams = true;
            break;
        }
        case 25u: {
            const uint8_t flags = cmd[1];
            const uint16_t src_off = rd_be16(cmd + 2);
            const uint16_t num_mats = rd_be16(cmd + 4);
            const bool is_3x4 = (flags & 0x0Fu) != 0u;
            const bool is_dq = (flags & 0x10u) != 0u;
            const uint32_t stride_in = is_3x4 ? 48u : 64u;
            if (num_mats > EDGE_HLE_MAX_SKIN_MATS ||
                static_cast<uint32_t>(src_off) + static_cast<uint32_t>(num_mats) * stride_in > job->input_size)
                return false;
            const uint8_t* src = job->input_buf + src_off;
            if (!is_3x4) {
                for (uint32_t m = 0; m < num_mats; ++m) {
                    const uint8_t* mp = src + m * 64u;
                    float* dst = ws->skin_mats + m * 12u;
                    for (uint32_t r = 0; r < 3u; ++r) {
                        dst[r * 4u + 0u] = rd_be_f32(mp + 0u  + r * 4u);
                        dst[r * 4u + 1u] = rd_be_f32(mp + 16u + r * 4u);
                        dst[r * 4u + 2u] = rd_be_f32(mp + 32u + r * 4u);
                        dst[r * 4u + 3u] = rd_be_f32(mp + 48u + r * 4u);
                    }
                }
            } else {
                for (uint32_t m = 0; m < num_mats; ++m) {
                    const uint8_t* mp = src + m * 48u;
                    float* dst = ws->skin_mats + m * 12u;
                    for (uint32_t j = 0; j < 12u; ++j) {
                        dst[j] = rd_be_f32(mp + j * 4u);
                    }
                }
            }
            if (is_dq) {
                convert_skin_mats_to_dq(ws->skin_mats, num_mats);
            }
            skin_mat_count = num_mats;
            skin_is_dq = is_dq;
            break;
        }
        case 26u: {
            if (!ops->read_dma_list) return false;
            const uint16_t list_off = rd_be16(cmd + 2);
            const uint16_t list_sz = rd_be16(cmd + 4);
            const uint16_t dst_off = rd_be16(cmd + 6);
            const uint8_t* list_src = in_blend ? ws->blend_buf : job->input_buf;
            const uint32_t list_lim = in_blend ? EDGE_HLE_BLEND_BUF_SIZE : job->input_size;
            if ((list_sz & 7u) != 0u || static_cast<uint32_t>(list_off) + list_sz > list_lim) return false;
            const uint32_t count = list_sz >> 3;
            if (count > 256u) return false;
            EdgeDmaListEntry entries[256];
            uint32_t valid_count = 0u;
            uint32_t total_bytes = 0u;
            for (uint32_t i = 0; i < count; ++i) {
                const uint32_t ctrl_sz = rd_be32(list_src + list_off + i * 8u);
                const uint32_t ea = rd_be32(list_src + list_off + i * 8u + 4u);
                const uint32_t sz = ctrl_sz & 0xFFFFu;
                if (sz > 16384u) return false;
                if (sz == 0u) continue;
                entries[valid_count++] = EdgeDmaListEntry{sz, ea};
                total_bytes += sz;
            }
            if (static_cast<uint32_t>(dst_off) + total_bytes > EDGE_HLE_BLEND_BUF_SIZE) return false;
            ensure_gpu_blend_buf();
            if (valid_count > 0u) {
                if (!ops->read_dma_list(ops->user, entries, valid_count, ws->blend_buf + dst_off))
                    return false;
            }
            break;
        }
        case 27u: {
            if (!has_op7) return false;
            const uint16_t src_off = rd_be16(cmd + 2);
            const uint16_t num_runs = rd_be16(cmd + 4);
            const uint8_t* src = has_blend_buf ? ws->blend_buf : job->input_buf;
            const uint32_t src_lim = has_blend_buf ? EDGE_HLE_BLEND_BUF_SIZE : job->input_size;
            if (static_cast<uint32_t>(src_off) + static_cast<uint32_t>(num_runs) * 2u > src_lim)
                return false;
            uint32_t prev_end = 0u;
            uint32_t cum = 0u;
            uint32_t valid_runs = 0u;
            for (uint32_t r = 0; r < num_runs; ++r) {
                const uint16_t w = rd_be16(src + src_off + r * 2u);
                const uint32_t cnt = w & 63u;
                if (cnt == 0u) continue;
                const uint32_t start_v = (w >> 6) & 0x3FFu;
                if (start_v < prev_end || start_v + cnt > num_verts || cum + cnt > EDGE_HLE_MAX_VERTS)
                    return false;
                prev_end = start_v + cnt;
                cum += cnt;
                ++valid_runs;
            }
            if (valid_runs > 0u) {
                const uint32_t runs_stage_off = stage_alloc(valid_runs * 4u, 4u);
                if (runs_stage_off == 0xFFFFFFFFu) return false;
                auto* out_runs = reinterpret_cast<uint32_t*>(stage_buf + runs_stage_off);
                uint32_t out_cum = 0u;
                uint32_t out_i = 0u;
                for (uint32_t r = 0; r < num_runs; ++r) {
                    const uint16_t w = rd_be16(src + src_off + r * 2u);
                    const uint32_t cnt = w & 63u;
                    if (cnt == 0u) continue;
                    const uint32_t start_v = (w >> 6) & 0x3FFu;
                    out_runs[out_i++] = (start_v & 0xFFFu) | ((cnt & 0x3Fu) << 12) | ((out_cum & 0x3FFFu) << 18);
                    out_cum += cnt;
                }
                cur_bs_runs_off = runs_stage_off;
            } else {
                cur_bs_runs_off = 0u;
            }
            cur_bs_num_runs = valid_runs;
            cur_bs_vert_count = cum;
            break;
        }
        case 28u: {
            const uint16_t sd_off = rd_be16(cmd + 2);
            const uint8_t* src = has_blend_buf ? ws->blend_buf : job->input_buf;
            const uint32_t src_lim = has_blend_buf ? EDGE_HLE_BLEND_BUF_SIZE : job->input_size;
            if (static_cast<uint32_t>(sd_off) + 2u > src_lim) return false;
            const uint16_t len = rd_be16(src + sd_off);
            if (len < 2u || len > EDGE_HLE_BS_SD_SIZE || static_cast<uint32_t>(sd_off) + len > src_lim)
                return false;
            std::memcpy(ws->bs_sd, src + sd_off, len);
            bs_sd_size = len;
            break;
        }
        case 29u: {
            if (seen_skin || seen_op42) return false;
            const int16_t w_raw = static_cast<int16_t>(rd_be16(cmd + 4));
            const float weight = static_cast<float>(w_raw) * (1.0f / 4096.0f);
            if (weight == 0.0f || cur_bs_vert_count == 0u) break;
            const uint32_t entry_idx = cmd[1];
            const uint32_t entry_off = 8u + entry_idx * 8u;
            if (entry_off + 8u > bs_sd_size) return false;
            const uint8_t* e = ws->bs_sd + entry_off;
            const uint8_t aid = e[0];
            const uint8_t cnt = e[1] & 0x0Fu;
            const uint8_t flg = e[1] & 0xF0u;
            const uint16_t qoff = rd_be16(e + 2);
            const uint32_t bits[4] = {e[4], e[5], e[6], e[7]};
            if (aid == 0u || cnt > 4u) return false;
            if (cnt == 0u) break;
            for (int c = 0; c < 4; ++c) {
                if (bits[c] > 21u) return false;
            }
            uint32_t target_in = 0xFFFFFFFFu;
            for (uint32_t ii = 0; ii < num_in; ++ii) {
                if (in_aid[ii] == aid) { target_in = ii; break; }
            }
            if (target_in == 0xFFFFFFFFu) return false;
            if (num_bs_ops >= EDGE_GPU_MAX_BS_OPS) return false;

            const uint8_t* q_base = (flg & 0x40u) ? ws->bs_sd : ws->sd0;
            const uint32_t q_lim = (flg & 0x40u) ? bs_sd_size : sd0_size;
            const bool has_iadd = (flg & 0x20u) != 0u;
            if (static_cast<uint32_t>(qoff) + static_cast<uint32_t>(cnt) * (has_iadd ? 12u : 8u) > q_lim)
                return false;

            EdgeGpuBsOpDesc& bo = bs_ops[num_bs_ops++];
            std::memset(&bo, 0, sizeof(bo));
            bo.in_idx = target_in;
            bo.cnt = cnt;
            bo.runs_off = cur_bs_runs_off;
            bo.num_runs = cur_bs_num_runs;
            bo.total_bits = bits[0] + bits[1] + bits[2] + bits[3];
            bo.weight = weight;
            bo.bits_packed = bits[0] | (bits[1] << 8) | (bits[2] << 16) | (bits[3] << 24);
            for (uint8_t c = 0; c < cnt; ++c) {
                bo.scale[c] = rd_be_f32(q_base + qoff + c * 4u);
                bo.bias[c] = rd_be_f32(q_base + qoff + cnt * 4u + c * 4u);
                bo.iadd[c] = has_iadd ? rd_be32(q_base + qoff + cnt * 8u + c * 4u) : 0u;
            }

            const uint8_t* src = has_blend_buf ? ws->blend_buf : job->input_buf;
            const uint32_t src_lim = has_blend_buf ? EDGE_HLE_BLEND_BUF_SIZE : job->input_size;
            const uint32_t data_off = rd_be16(cmd + 2);
            const uint32_t needed_bytes = (cur_bs_vert_count * bo.total_bits + 7u) >> 3;
            if (data_off + needed_bytes > src_lim) return false;
            const uint32_t aligned_bytes = (needed_bytes + 3u) & ~3u;
            if (aligned_bytes > 0u) {
                const uint32_t d_stage_off = stage_alloc(aligned_bytes, 4u);
                if (d_stage_off == 0xFFFFFFFFu) return false;
                if (needed_bytes > 0u) {
                    std::memcpy(stage_buf + d_stage_off, src + data_off, needed_bytes);
                }
                if (aligned_bytes > needed_bytes) {
                    std::memset(stage_buf + d_stage_off + needed_bytes, 0, aligned_bytes - needed_bytes);
                }
                bo.data_off = d_stage_off;
            } else {
                bo.data_off = 0u;
            }
            bs_attr_mask |= (1u << target_in);
            break;
        }
        case 30u:
            break;
        case 31u:
            has_op31 = true;
            break;
        case 33u: {
            if (!has_skin_streams || seen_skin || seen_op42 || desc.pos_in_idx == 0xFFFFFFFFu)
                return false;
            const uint8_t flags = cmd[1];
            const uint8_t mode = static_cast<uint8_t>(flags & 7u);
            const bool op33_dq = (flags & 0x10u) != 0u;
            if (op33_dq != skin_is_dq) return false;
            if (op33_dq) {
                if (mode != 1u && mode != 7u) return false;
                if (mode == 7u && (desc.norm_in_idx == 0xFFFFFFFFu || desc.tan_in_idx == 0xFFFFFFFFu))
                    return false;
            }
            const uint32_t num_blocks = (num_verts + 3u) >> 2;
            const uint32_t blocks_stage_off = stage_alloc(num_blocks * 4u, 4u);
            if (blocks_stage_off == 0xFFFFFFFFu) return false;
            auto* blocks = reinterpret_cast<uint32_t*>(stage_buf + blocks_stage_off);
            uint32_t p0 = 0u, p1 = 0u, p2 = 0u, p3 = 0u, blk = 0u;
            while (p0 < skin_s0_sz) {
                const uint8_t b = skin_s0_ptr[p0++];
                if (b == 0x08u) break;
                if (blk >= num_blocks) return false;
                if (b == 0x00u) {
                    if (blk == 0u) return false;
                    blocks[blk] = blocks[blk - 1u];
                    blk++;
                    continue;
                }
                if ((p1 > 0x7FFFu) || (p2 > 0x7FFFu) || ((p3 & 3u) != 0u) || ((p3 >> 2) > 0x7FFFu))
                    return false;
                uint32_t stype = 0u, ipos = 0u;
                const uint32_t wpos = p3 >> 2;
                switch (b) {
                case 0x04u:
                    if (p1 + 1u > skin_s1_cnt) return false;
                    if ((static_cast<uint32_t>(rd_be16(skin_s1_ptr + p1 * 2u) & ~7u) / 48u) >= skin_mat_count)
                        return false;
                    stype = 0u; ipos = p1; p1 += 1u;
                    break;
                case 0x02u:
                    if (p2 + 4u > skin_s2_cnt) return false;
                    for (uint32_t k = 0; k < 4u; ++k) {
                        if ((static_cast<uint32_t>(rd_be16(skin_s2_ptr + (p2 + k) * 2u) & ~7u) / 48u) >= skin_mat_count)
                            return false;
                    }
                    stype = 1u; ipos = p2; p2 += 4u;
                    break;
                case 0x06u:
                    stype = 2u; ipos = p1;
                    for (;;) {
                        if (p1 + 1u > skin_s1_cnt || p3 + 4u > skin_s3_cnt) return false;
                        const uint16_t entry = rd_be16(skin_s1_ptr + p1 * 2u);
                        if ((static_cast<uint32_t>(entry & ~7u) / 48u) >= skin_mat_count)
                            return false;
                        p1 += 1u; p3 += 4u;
                        if ((entry & 4u) == 0u) break;
                    }
                    break;
                case 0x0Au:
                    stype = 3u; ipos = p2;
                    for (;;) {
                        if (p2 + 4u > skin_s2_cnt || p3 + 4u > skin_s3_cnt) return false;
                        for (uint32_t k = 0; k < 4u; ++k) {
                            if ((static_cast<uint32_t>(rd_be16(skin_s2_ptr + (p2 + k) * 2u) & ~7u) / 48u) >= skin_mat_count)
                                return false;
                        }
                        const uint16_t cont = rd_be16(skin_s2_ptr + (p2 + 3u) * 2u) & 4u;
                        p2 += 4u; p3 += 4u;
                        if (cont == 0u) break;
                    }
                    break;
                default:
                    return false;
                }
                blocks[blk++] = stype | (ipos << 2) | (wpos << 17);
            }
            if (blk != num_blocks) return false;

            const uint32_t mats_bytes = skin_mat_count * 48u;
            const uint32_t mats_stage_off = stage_alloc(mats_bytes, 16u);
            if (mats_stage_off == 0xFFFFFFFFu) return false;
            if (mats_bytes > 0u) {
                std::memcpy(stage_buf + mats_stage_off, ws->skin_mats, mats_bytes);
            }

            if (skin_s1_sz > 0u) {
                if (nchunks >= EDGE_GPU_MAX_CHUNKS) return false;
                desc.skin_s1_off = packed_off;
                chunks[nchunks++] = EdgeGpuChunk{skin_s1_ptr, skin_s1_sz};
                packed_off += (skin_s1_sz + 3u) & ~3u;
            }
            if (skin_s2_sz > 0u) {
                if (nchunks >= EDGE_GPU_MAX_CHUNKS) return false;
                desc.skin_s2_off = packed_off;
                chunks[nchunks++] = EdgeGpuChunk{skin_s2_ptr, skin_s2_sz};
                packed_off += (skin_s2_sz + 3u) & ~3u;
            }
            if (skin_s3_cnt > 0u) {
                if (nchunks >= EDGE_GPU_MAX_CHUNKS) return false;
                desc.skin_s3_off = packed_off;
                chunks[nchunks++] = EdgeGpuChunk{skin_s3_ptr, skin_s3_cnt};
                packed_off += (skin_s3_cnt + 3u) & ~3u;
            }

            desc.has_skin = op33_dq ? 2u : 1u;
            desc.skin_mode = mode;
            desc.skin_mat_count = skin_mat_count;
            desc.skin_mats_off = mats_stage_off;
            desc.skin_blocks_off = blocks_stage_off;
            seen_skin = true;
            break;
        }
        case 35u: {
            if (!has_morph_targets || !lod_morph_count || morph_weight >= 1.0f) break;
            static const bool enabled = [] {
                const char* value = std::getenv("EDGE_GPU_LOD");
                return value && value[0] == '1';
            }();
            if (!enabled || seen_op42 || has_cull_op || !has_op7 || !morph_data ||
                nchunks >= EDGE_GPU_MAX_CHUNKS) return false;
            const uint32_t count = std::min(lod_morph_count, morph_target_count);
            if (!count) break;
            // CPU updates vertices in ascending order. Reject references to
            // earlier modified vertices, which would need serial evaluation.
            for (uint32_t i = 0; i < count; ++i) {
                const uint32_t dst = rd_be16(morph_data + 2u*i);
                if (dst >= num_verts || (dst >= lod_start_vert && dst < lod_start_vert+i))
                    return false;
            }
            desc.morph_range = lod_start_vert | (count << 16);
            desc.morph_t = 1.0f - (morph_weight > 0.0f ? morph_weight : 0.0f);
            desc.morph_indices = packed_off;
            chunks[nchunks++] = EdgeGpuChunk{morph_data, count*2u};
            packed_off += (count*2u+3u)&~3u;
            break;
        }
        case 37u:
        case 38u:
            has_cull_op = true;
            break;
        case 39u:
            break;
        case 42u: {
            if (!has_op7 || !has_op8) return false;
            seen_op42 = true;
            const uint32_t stream_idx = (cmd[1] >> 4) & 7u;
            if (sd0_size < 4u + stream_idx * 2u) return false;
            const uint16_t s_off = rd_be16(ws->sd0 + 2u + stream_idx * 2u);
            if (s_off == 0u || static_cast<uint32_t>(s_off) + 4u > sd0_size) return false;
            const uint16_t n_attr = rd_be16(ws->sd0 + s_off);
            const uint16_t orig_stride = rd_be16(ws->sd0 + s_off + 2u);
            const uint32_t gpu_stride = (static_cast<uint32_t>(orig_stride) + 3u) & ~3u;
            if (gpu_stride == 0u || gpu_stride > EDGE_GPU_MAX_STRIDE_BYTES) return false;
            if (stream_map[stream_idx] == 0xFFFFFFFFu) {
                if (num_streams >= EDGE_GPU_MAX_STREAMS) return false;
                const uint32_t gs = num_streams++;
                stream_map[stream_idx] = gs;
                desc.stream_orig_stride[gs] = orig_stride;
                desc.stream_gpu_stride[gs]  = gpu_stride;
                desc.stream_vb_off[gs]      = vb_cursor;
                vb_cursor = (vb_cursor + num_verts * gpu_stride + 15u) & ~15u;
            }
            const uint32_t gs = stream_map[stream_idx];
            op42_streams[stream_idx] = true;
            const uint32_t q_table_off = static_cast<uint32_t>(s_off) + 4u + static_cast<uint32_t>(n_attr) * 4u;
            for (uint16_t ai = 0; ai < n_attr; ++ai) {
                if (num_out >= EDGE_GPU_MAX_OUT_ATTRS) return false;
                const uint32_t w = rd_be32(ws->sd0 + s_off + 4u + ai * 4u);
                const uint8_t aid = static_cast<uint8_t>((w >> 24) & 0xFFu);
                const uint8_t fmt = static_cast<uint8_t>((w >> 20) & 0xFu);
                const uint8_t cnt = static_cast<uint8_t>((w >> 16) & 0xFu);
                const uint8_t flg = static_cast<uint8_t>((w >> 12) & 0xFu);
                const uint8_t qidx = static_cast<uint8_t>((w >> 8) & 0xFu);
                const uint32_t aoff = w & 0xFFu;
                if (fmt > 6u) return false;
                uint32_t found_in = 0xFFFFFFFFu;
                for (uint32_t ii = 0; ii < num_in; ++ii) {
                    if (in_aid[ii] == aid) { found_in = ii; break; }
                }
                if (found_in == 0xFFFFFFFFu && aid == 41u && has_op46) {
                    found_in = 0xFFFFFFFEu;
                }
                float inv_scale[4] = {1.0f, 1.0f, 1.0f, 1.0f};
                float base_bias[4] = {0.0f, 0.0f, 0.0f, 0.0f};
                if (flg & 8u) {
                    const uint16_t qoff = rd_be16(ws->sd0 + q_table_off + qidx * 2u);
                    for (uint8_t k = 0; k < cnt && k < 4u; ++k) {
                        const float qs = rd_be_f32(ws->sd0 + qoff + k * 4u);
                        const float qb = rd_be_f32(ws->sd0 + qoff + cnt * 4u + k * 4u);
                        inv_scale[k] = s_rcp_f32(qs);
                        base_bias[k] = -qb * inv_scale[k];
                    }
                }
                const float fsc = kOutFmtScale[fmt & 7u];
                const float fbs = kOutFmtBias[fmt & 7u];
                EdgeGpuOutAttrDesc& oa = desc.out_attrs[num_out++];
                oa.in_idx = found_in;
                oa.fmt = fmt;
                oa.cnt = cnt;
                oa.do_scale = (flg & 8u) ? 1u : 0u;
                oa.stream_idx = gs;
                oa.attr_off = aoff;
                for (int k = 0; k < 4; ++k) {
                    oa.sc[k] = inv_scale[k] * fsc;
                    oa.bs[k] = std::fmaf(base_bias[k], fsc, fbs);
                }
                if (aid != 0u) {
                    for (uint32_t slot = 0; slot < 16u; ++slot) {
                        if (rsx_slot_ids[slot] == aid) {
                            desc.slot_has_edge[slot] = 1u;
                            desc.slot_vb_off[slot] = desc.stream_vb_off[gs] + aoff;
                            desc.slot_gpu_stride[slot] = desc.stream_gpu_stride[gs];
                            break;
                        }
                    }
                }
            }
            break;
        }
        case 45u: {
            const uint16_t off = rd_be16(cmd + 2);
            if (static_cast<uint32_t>(off) + 80u > job->input_size) return false;
            const uint32_t nocc = rd_be32(job->input_buf + off + 64u);
            if (nocc > EDGE_HLE_MAX_OCCLUDERS ||
                static_cast<uint32_t>(off) + 80u + nocc * 64u > job->input_size)
                return false;
            break;
        }
        case 46u:
            has_op46 = true;
            break;
        case 0u:
            done_scan = true;
            break;
        default:
            return false;
        }
    }

    if (!has_op4 || !has_op7 || !has_op8 || !has_op12 || num_streams == 0u) return false;
    /* Compute exact RSX patch word count including alignment NOPs. */
    uint32_t patch_words_needed = (is_ring_mode ? 2u : 0u) + 4u;
    for (uint32_t slot = 0; slot < 16u; ++slot) {
        if (desc.slot_has_edge[slot]) patch_words_needed += 2u;
    }
    if (num_tris > 0u) {
        patch_words_needed += 2u; /* SET_BEGIN_END(5) */
        if (((jts_head_ea + patch_words_needed * 4u) & 124u) == 120u) patch_words_needed += 1u;
        patch_words_needed += 2u; /* DRAW_INDEX_ARRAY sentinel */
        if (((jts_head_ea + patch_words_needed * 4u) & 124u) == 124u) patch_words_needed += 1u;
        patch_words_needed += 2u; /* SET_BEGIN_END(0) */
    }
    if (patch_words_needed * 4u > jts_head_size) return false;

    /* Finalize stage buffer chunk and relocate all stage-relative offsets */
    if (num_bs_ops > 0u || stage_used > 0u) {
        const uint32_t stage_base = packed_off;
        if (num_bs_ops > 0u) {
            const uint32_t bs_ops_stage_off = stage_alloc(num_bs_ops * static_cast<uint32_t>(sizeof(EdgeGpuBsOpDesc)), 16u);
            if (bs_ops_stage_off == 0xFFFFFFFFu) return false;
            for (uint32_t i = 0; i < num_bs_ops; ++i) {
                bs_ops[i].runs_off += stage_base;
                bs_ops[i].data_off += stage_base;
            }
            std::memcpy(stage_buf + bs_ops_stage_off, bs_ops, num_bs_ops * sizeof(EdgeGpuBsOpDesc));
            desc.num_bs_ops = num_bs_ops;
            desc.bs_ops_off = stage_base + bs_ops_stage_off;
            desc.bs_attr_mask = bs_attr_mask;
        }
        if (desc.has_skin != 0u) {
            desc.skin_mats_off += stage_base;
            desc.skin_blocks_off += stage_base;
        }
        if (stage_used > 0u) {
            if (nchunks >= EDGE_GPU_MAX_CHUNKS) return false;
            chunks[nchunks++] = EdgeGpuChunk{stage_buf, stage_used};
            packed_off += (stage_used + 3u) & ~3u;
        }
    }

    desc.num_verts = num_verts;
    desc.num_active_verts = num_verts;
    desc.num_tris = num_tris;
    desc.num_in_attrs = num_in;
    desc.num_out_attrs = num_out;
    desc.num_streams = num_streams;
    desc.total_vb_bytes = vb_cursor;

    if (has_cull_op && has_vp && desc.pos_in_idx != 0xFFFFFFFFu) {
        float M[16];
        if (has_local_mat) {
            for (int i = 0; i < 4; ++i) {
                const float m0 = mvp[i * 4 + 0], m1 = mvp[i * 4 + 1],
                            m2 = mvp[i * 4 + 2], m3 = mvp[i * 4 + 3];
                for (int j = 0; j < 4; ++j) {
                    float acc = local_mat[0 * 4 + j] * m0;
                    acc = std::fmaf(m1, local_mat[1 * 4 + j], acc);
                    acc = std::fmaf(m2, local_mat[2 * 4 + j], acc);
                    acc = std::fmaf(m3, local_mat[3 * 4 + j], acc);
                    M[i * 4 + j] = acc;
                }
            }
        } else {
            std::memcpy(M, mvp, sizeof(M));
        }
        const bool is_msaa4 = ((cull_mode | 4u) == 5u);
        const float base_bias = (is_msaa4 ? 0.3125f : 0.5f) +
                                (cull_mode > 0u ? std::bit_cast<float>(0xBE80BE80u) : 0.0f);
        const float ox = vpt[1] - static_cast<float>(s_left) + base_bias;
        const float oy = vpt[3] - static_cast<float>(s_top) + base_bias;
        desc.has_cull = 1u;
        desc.is_msaa4 = is_msaa4 ? 1u : 0u;
        desc.clip_and_mask = no_clip ? 1u : 7u;
        desc.check_winding = op5_disable_bf ? 0u : 1u;
        desc.flip_wind = (front_face != 0u) ? 1u : 0u;
        desc.mask_sub = (cull_mode > 0u) ? -1 : -2;
        desc.sw = static_cast<float>(s_right - s_left);
        desc.sh = static_cast<float>(s_bot - s_top);
        for (int j = 0; j < 4; ++j) {
            desc.r0[j] = std::fmaf(M[0 + j], vpt[0], M[12 + j] * ox);
            desc.r1[j] = std::fmaf(M[4 + j], vpt[2], M[12 + j] * oy);
            desc.r2[j] = M[8 + j];
            desc.r3[j] = M[12 + j];
        }
    }

    bool aabb_culled = false;
    if (num_tris == 0u) {
        g_aabb_cul_tris0.fetch_add(1, std::memory_order_relaxed);
        aabb_culled = true;
    } else if (desc.has_skin == 0u && num_bs_ops == 0u && gpu_edge_aabb_enabled()) {
        aabb_culled = edge_aabb_frustum_culled(desc, no_clip != 0u, pos_op9_ptr, gpu_edge_aabb_stats_enabled());
    }
    if (aabb_culled) {
        if (is_ring_mode && jts_tail_ea != 0u) {
            uint8_t tail_buf[16];
            wr_be32(tail_buf + 0,  0x00041D6Cu);
            wr_be32(tail_buf + 4,  ring_label_ea & 0xFF0u);
            wr_be32(tail_buf + 8,  0x00041D74u);
            wr_be32(tail_buf + 12, ring_current_ea);
            ops->write_rsx_patch(ops->user, jts_tail_ea, tail_buf, 16u, true);
        }
        const uint8_t zeros[256]{};
        ops->write_rsx_patch(ops->user, jts_head_ea, zeros, jts_head_size, false);
        if (has_op31 && ops->on_input_consumed) ops->on_input_consumed(ops->user);

        out_res->status = EDGE_HLE_OK;
        out_res->gpu_offloaded = 1u;
        out_res->gpu_culled = 1u;
        out_res->gpu_skinned = (desc.has_skin != 0u) ? 1u : 0u;
        out_res->gpu_blended = (desc.num_bs_ops > 0u) ? 1u : 0u;
        out_res->num_verts = num_verts;
        out_res->num_active_verts = num_verts;
        out_res->num_idx_in = num_tris * 3u;
        out_res->num_idx_out = 0u;
        out_res->output_ea = 0u;
        out_res->output_bytes = 0u;
        out_res->op_count = op_count;
        out_res->op_mask = mask;
        return true;
    }

    uint32_t gpu_slot = 0u, gpu_gen = 0u;
    if (!rsx_d3d12_edge_gpu_submit(&desc, chunks, nchunks, &gpu_slot, &gpu_gen))
        return false;

    /* Reserve 128-byte sentinel in RSX ring/shared buffer */
    EdgeRingReserveReq rreq{};
    rreq.ring_or_shared_ea = ring_or_shared_ea;
    rreq.spu_id = job->spu_id;
    rreq.req_bytes = 128u;
    rreq.is_ring_mode = is_ring_mode ? 1u : 0u;
    rreq.ring_start_ea = ring_start_ea;
    rreq.ring_end_ea = ring_end_ea;
    rreq.ring_current_ea = ring_current_ea;
    rreq.ring_label_ea = ring_label_ea;
    EdgeRingReserveRes rres{};
    if (!ops->reserve_ring(ops->user, &rreq, &rres) || rres.alloc_ea == 0u) {
        const uint8_t zeros[4]{};
        ops->write_rsx_patch(ops->user, jts_head_ea, zeros, 4u, false);
        out_res->status = EDGE_HLE_ALLOC_FAILED;
        out_res->op_mask = mask;
        return true;
    }

    EdgeGpuSentinel sen{};
    out_res->gpu_lod = desc.morph_range != 0;
    sen.magic = EDGE_GPU_MAGIC;
    sen.slot = gpu_slot;
    sen.gen = gpu_gen;
    sen.alloc_ea = rres.alloc_ea;
    if (!ops->write_ea(ops->user, rres.alloc_ea, &sen, sizeof(sen))) {
        out_res->status = EDGE_HLE_ERROR;
        out_res->op_mask = mask;
        return true;
    }

    if (is_ring_mode && jts_tail_ea != 0u) {
        uint8_t tail_buf[16];
        wr_be32(tail_buf + 0,  0x00041D6Cu);
        wr_be32(tail_buf + 4,  ring_label_ea & 0xFF0u);
        wr_be32(tail_buf + 8,  0x00041D74u);
        wr_be32(tail_buf + 12, rres.new_current_ea);
        ops->write_rsx_patch(ops->user, jts_tail_ea, tail_buf, 16u, true);
    }

    uint8_t head_buf[256]{};
    uint32_t p = 0u;
    bool overflow = false;
    const uint32_t max_words = jts_head_size >> 2;
    auto emit_w = [&](uint32_t w) noexcept {
        if (p < max_words) {
            wr_be32(head_buf + (p++) * 4u, w);
        } else {
            overflow = true;
        }
    };
    if (is_ring_mode) { emit_w(0x00041710u); emit_w(0u); }
    for (uint32_t slot = 0; slot < 16u; ++slot) {
        if (desc.slot_has_edge[slot]) {
            emit_w(0x00041680u + slot * 4u);
            emit_w((rres.alloc_ea - rsx_base_ea) + 32u + slot * 4u);
        }
    }
    const uint32_t idx_rsx_off = rres.alloc_ea - rsx_base_ea;
    emit_w(0x0004181Cu); emit_w(idx_rsx_off & 0x7FFFFFFFu);
    emit_w(0x00041820u); emit_w(0x10u | (idx_rsx_off >> 31));
    if (num_tris > 0u) {
        emit_w(0x00041808u); emit_w(5u);
        if (((jts_head_ea + p * 4u) & 124u) == 120u) emit_w(0u);
        emit_w(0x40041824u); emit_w((2u << 24) | 0u); /* sentinel count=3, first=0 */
        if (((jts_head_ea + p * 4u) & 124u) == 124u) emit_w(0u);
        emit_w(0x00041808u); emit_w(0u);
    }
    if (overflow) {
        std::memset(head_buf, 0, jts_head_size);
    }
    ops->write_rsx_patch(ops->user, jts_head_ea, head_buf, jts_head_size, false);
    if (has_op31 && ops->on_input_consumed) ops->on_input_consumed(ops->user);

    out_res->status = EDGE_HLE_OK;
    out_res->gpu_offloaded = 1u;
    out_res->gpu_skinned = (desc.has_skin != 0u) ? 1u : 0u;
    out_res->gpu_blended = (desc.num_bs_ops > 0u) ? 1u : 0u;
    out_res->num_verts = num_verts;
    out_res->num_active_verts = num_verts;
    out_res->num_idx_in = num_tris * 3u;
    out_res->num_idx_out = num_tris * 3u;
    out_res->output_ea = rres.alloc_ea;
    out_res->output_bytes = 128u;
    out_res->op_count = op_count;
    out_res->op_mask = mask;
    return true;
}

void edge_hle_get_aabb_diag(EdgeAabbDiag* out) {
    if (!out) return;
    out->no_cull    = g_aabb_no_cull.load(std::memory_order_relaxed);
    out->no_pos     = g_aabb_no_pos.load(std::memory_order_relaxed);
    out->op9_ok     = g_aabb_op9_ok.load(std::memory_order_relaxed);
    out->op9_skip   = g_aabb_op9_skip.load(std::memory_order_relaxed);
    out->bad_q      = g_aabb_bad_q.load(std::memory_order_relaxed);
    out->straddle_w = g_aabb_straddle_w.load(std::memory_order_relaxed);
    out->inside     = g_aabb_inside.load(std::memory_order_relaxed);
    out->cul_tris0  = g_aabb_cul_tris0.load(std::memory_order_relaxed);
    out->cul_w      = g_aabb_cul_w.load(std::memory_order_relaxed);
    out->cul_z      = g_aabb_cul_z.load(std::memory_order_relaxed);
    out->cul_xy     = g_aabb_cul_xy.load(std::memory_order_relaxed);
}

EdgeJobResult edge_hle_run_job(const EdgeJobInput* job, const EdgeHostOps* ops, EdgeWorkspace* ws) {
    EdgeJobResult res{};
    if (!job || !job->input_buf || job->input_size < 4u || !ops || !ws) {
        res.status = EDGE_HLE_ERROR;
        return res;
    }

    const uint64_t mask = job->pre_scanned_mask ? job->pre_scanned_mask
                                                : edge_hle_scan_opcode_mask(job->input_buf, job->input_size);
    res.op_mask = mask;
    if (!edge_hle_can_handle(mask)) {
        res.status = EDGE_HLE_UNSUPPORTED_OPCODE;
        return res;
    }

    const MxcsrGuard mxcsr_guard;
    if (try_run_gpu_edge_job(job, ops, ws, mask, &res)) {
        return res;
    }
    EdgeHleContext ctx;
    ctx.spu_id = job->spu_id;

    const uint32_t bc_end_raw = rd_be16(job->input_buf);
    const uint32_t main_limit = (bc_end_raw >= 4u && bc_end_raw <= job->input_size) ? bc_end_raw : job->input_size;
    bool in_blend = false;
    uint32_t call_depth = 0u;
    uint32_t ret_pos[2]{};
    bool ret_in_blend[2]{};
    uint32_t pos = 2u;

    for (;;) {
        const uint8_t* cur_buf = in_blend ? ws->blend_buf : job->input_buf;
        const uint32_t cur_limit = in_blend ? EDGE_HLE_BLEND_BUF_SIZE : main_limit;
        if (pos + 2u > cur_limit || res.op_count >= 4096u) {
            break;
        }
        const uint8_t* cmd = cur_buf + pos;
        const uint8_t op = cmd[0];
        if (op >= EDGE_HLE_NUM_OPCODES || kOpcodeLenHw[op] == 0u) {
            res.op_mask |= (op < 63u) ? (1ULL << op) : (1ULL << 63);
            res.status = EDGE_HLE_UNSUPPORTED_OPCODE;
            res.err_op = op;
            res.err_flags = cmd[1];
            return res;
        }
        res.op_mask |= (1ULL << op);
        const uint32_t len_bytes = static_cast<uint32_t>(kOpcodeLenHw[op]) * 2u;
        if (pos + len_bytes > cur_limit) {
            res.status = EDGE_HLE_ERROR;
            res.err_op = op;
            res.err_flags = cmd[1];
            res.err_info = static_cast<uint16_t>(pos);
            return res;
        }
        pos += len_bytes;
        ++res.op_count;

        switch (op) {
        case 1u:
            ensure_blend_buf(ctx, ws, job);
            pos = rd_be16(cmd + 2);
            in_blend = true;
            break;
        case 2u:
            if (call_depth >= 2u) {
                res.status = EDGE_HLE_ERROR;
                res.err_op = op;
                res.err_flags = cmd[1];
                return res;
            }
            ensure_blend_buf(ctx, ws, job);
            ret_pos[call_depth] = pos;
            ret_in_blend[call_depth] = in_blend;
            ++call_depth;
            pos = rd_be16(cmd + 2);
            in_blend = true;
            break;
        case 3u:
            if (call_depth == 0u) {
                res.status = EDGE_HLE_ERROR;
                res.err_op = op;
                res.err_flags = cmd[1];
                return res;
            }
            --call_depth;
            pos = ret_pos[call_depth];
            in_blend = ret_in_blend[call_depth];
            break;
        case 4u: {
            EdgeJobStatus st = EDGE_HLE_ERROR;
            if (!handle_op4(ctx, job, ops, rd_be16(cmd + 2), &st)) {
                res.status = st;
                res.err_op = op;
                res.err_flags = cmd[1];
                res.err_info = ctx.err_info;
                return res;
            }
            break;
        }
        case 5u:
            if (!handle_op5(ctx, job, cmd)) {
                res.status = EDGE_HLE_ERROR;
                res.err_op = op;
                res.err_flags = cmd[1];
                return res;
            }
            break;
        case 7u:
            if (!handle_op7(ctx, job, cmd)) {
                res.status = EDGE_HLE_ERROR;
                res.err_op = op;
                res.err_flags = cmd[1];
                return res;
            }
            break;
        case 8u:
            if (!handle_op8(ctx, ws, job, cmd)) {
                res.status = EDGE_HLE_ERROR;
                res.err_op = op;
                res.err_flags = cmd[1];
                return res;
            }
            break;
        case 9u:
            if (!handle_op9(ctx, ws, job, cmd)) {
                res.status = EDGE_HLE_ERROR;
                res.err_op = op;
                res.err_flags = cmd[1];
                return res;
            }
            break;
        case 10u:
            if (!handle_op10(ctx, ws, job, cmd)) {
                res.status = EDGE_HLE_ERROR;
                res.err_op = op;
                res.err_flags = cmd[1];
                return res;
            }
            break;
        case 12u:
            if (!handle_op12(ctx, ws, job, cmd)) {
                res.status = EDGE_HLE_ERROR;
                res.err_op = op;
                res.err_flags = cmd[1];
                return res;
            }
            break;
        case 14u:
            if (!handle_op14(ctx, job, cmd)) {
                res.status = EDGE_HLE_ERROR;
                res.err_op = op;
                res.err_flags = cmd[1];
                return res;
            }
            break;
        case 15u:
            if (!handle_op15(ctx, job, cmd)) {
                res.status = EDGE_HLE_ERROR;
                res.err_op = op;
                res.err_flags = cmd[1];
                return res;
            }
            break;
        case 19u:
            if (!handle_op19(ctx, job, cmd)) {
                res.status = EDGE_HLE_ERROR;
                res.err_op = op;
                res.err_flags = cmd[1];
                return res;
            }
            break;
        case 20u:
            if (!handle_op20(ctx, ws, job, cmd)) {
                res.status = EDGE_HLE_ERROR;
                res.err_op = op;
                res.err_flags = cmd[1];
                return res;
            }
            break;
        case 24u:
            if (!handle_op24(ctx, ws, job, cmd)) {
                res.status = EDGE_HLE_ERROR;
                res.err_op = op;
                res.err_flags = cmd[1];
                return res;
            }
            break;
        case 25u:
            if (!handle_op25(ctx, ws, job, cmd)) {
                res.status = EDGE_HLE_ERROR;
                res.err_op = op;
                res.err_flags = cmd[1];
                res.err_info = ctx.err_info;
                return res;
            }
            break;
        case 26u:
            if (!handle_op26(ctx, ws, job, ops, cmd, in_blend)) {
                res.status = EDGE_HLE_ERROR;
                res.err_op = op;
                res.err_flags = cmd[1];
                res.err_info = ctx.err_info;
                return res;
            }
            break;
        case 27u:
            if (!handle_op27(ctx, ws, job, cmd)) {
                res.status = EDGE_HLE_ERROR;
                res.err_op = op;
                res.err_flags = cmd[1];
                res.err_info = ctx.err_info;
                return res;
            }
            break;
        case 28u:
            if (!handle_op28(ctx, ws, job, cmd)) {
                res.status = EDGE_HLE_ERROR;
                res.err_op = op;
                res.err_flags = cmd[1];
                res.err_info = ctx.err_info;
                return res;
            }
            break;
        case 29u:
            if (!handle_op29(ctx, ws, job, cmd)) {
                res.status = EDGE_HLE_ERROR;
                res.err_op = op;
                res.err_flags = cmd[1];
                res.err_info = ctx.err_info;
                return res;
            }
            break;
        case 30u:
            // Synchronous HLE MFC_GETL already completes inside handle_op26.
            break;
        case 31u:
            if (ops->on_input_consumed) {
                ops->on_input_consumed(ops->user);
            }
            break;
        case 33u:
            if (!handle_op33(ctx, ws, cmd)) {
                res.status = EDGE_HLE_ERROR;
                res.err_op = op;
                res.err_flags = cmd[1];
                res.err_info = ctx.err_info;
                return res;
            }
            break;
        case 34u:
            if (!handle_op34(ctx, ws, cmd)) {
                res.status = EDGE_HLE_ERROR;
                res.err_op = op;
                res.err_flags = cmd[1];
                res.err_info = ctx.err_info;
                return res;
            }
            break;
        case 35u:
            if (!handle_op35(ctx, ws)) {
                res.status = EDGE_HLE_ERROR;
                res.err_op = op;
                res.err_flags = cmd[1];
                return res;
            }
            break;
        case 37u:
            if (!handle_cull(ctx, ws, false)) {
                res.status = EDGE_HLE_ERROR;
                res.err_op = op;
                res.err_flags = cmd[1];
                return res;
            }
            break;
        case 38u:
            if (!handle_cull(ctx, ws, true)) {
                res.status = EDGE_HLE_ERROR;
                res.err_op = op;
                res.err_flags = cmd[1];
                return res;
            }
            break;
        case 39u:
            if (!handle_op39(ctx, ws)) {
                res.status = EDGE_HLE_ERROR;
                res.err_op = op;
                res.err_flags = cmd[1];
                return res;
            }
            break;
        case 42u: {
            EdgeJobStatus st = handle_op42(ctx, ws, ops, cmd);
            if (st != EDGE_HLE_OK) {
                res.status = st;
                res.err_op = op;
                res.err_flags = cmd[1];
                res.err_info = ctx.err_info;
                return res;
            }
            break;
        }
        case 45u:
            if (!handle_op45(ctx, ws, job, cmd)) {
                res.status = EDGE_HLE_ERROR;
                res.err_op = op;
                res.err_flags = cmd[1];
                return res;
            }
            break;
        case 46u:
            if (!handle_op46(ctx, ws)) {
                res.status = EDGE_HLE_ERROR;
                res.err_op = op;
                res.err_flags = cmd[1];
                return res;
            }
            break;
        case 0u: {
            EdgeJobStatus st = handle_op0(ctx, ws, ops);
            res.status = st;
            if (st != EDGE_HLE_OK) {
                res.err_op = op;
                res.err_flags = cmd[1];
            }
            res.num_verts = ctx.num_verts;
            res.num_active_verts = ctx.num_active_verts;
            res.num_idx_in = ctx.num_idx_in;
            res.num_idx_out = ctx.num_idx_out;
            res.output_ea = ctx.first_output_ea;
            res.output_bytes = ctx.total_output_bytes;
            return res;
        }
        default:
            res.status = EDGE_HLE_UNSUPPORTED_OPCODE;
            res.err_op = op;
            res.err_flags = cmd[1];
            return res;
        }
    }

    res.status = EDGE_HLE_ERROR;
    res.err_info = static_cast<uint16_t>(pos);
    return res;
}
