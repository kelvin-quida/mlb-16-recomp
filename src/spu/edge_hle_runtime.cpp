#include "edge_hle_runtime.h"
#include "edge_hle.h"
#include "spu_dma.h"
#include "spu_coherency.h"
#include "spu_coh_bitmap.h"

#include <atomic>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <memory>
#include <mutex>
#include <thread>
#include <immintrin.h>

extern "C" {
extern void (*g_spu_put_hook)(uint32_t ea, uint32_t size);
extern void (*g_spu_line_commit_hook)(uint32_t line_ea);
void spu_taskset_line_committed(uint32_t line_ea);
void spu_indirect_branch(spu_context* ctx);
void spu_drain_call(spu_context* ctx, uint32_t return_pc);
void spu_img_restore(spu_context* ctx, int32_t saved_img);
}

namespace {

inline uint32_t rd_be32(const uint8_t* p) noexcept {
    uint32_t v;
    std::memcpy(&v, p, 4);
#if defined(_MSC_VER)
    return _byteswap_ulong(v);
#else
    return __builtin_bswap32(v);
#endif
}

inline void wr_be32(uint8_t* p, uint32_t v) noexcept {
#if defined(_MSC_VER)
    uint32_t s = _byteswap_ulong(v);
#else
    uint32_t s = __builtin_bswap32(v);
#endif
    std::memcpy(p, &s, 4);
}

inline uint32_t bswap32(uint32_t v) noexcept {
#if defined(_MSC_VER)
    return _byteswap_ulong(v);
#else
    return __builtin_bswap32(v);
#endif
}

struct RuntimeConfig {
    bool enabled = true;
    bool stats = false;
};

RuntimeConfig g_cfg{};
std::once_flag g_cfg_once;

void init_config() noexcept {
    const char* env_hle = std::getenv("EDGE_HLE");
    const char* env_stats = std::getenv("EDGE_HLE_STATS");

    if (env_hle) {
        g_cfg.enabled = std::strcmp(env_hle, "1") == 0;
    }

    g_cfg.stats = (env_stats && env_stats[0] != '\0' && !(env_stats[0] == '0' && env_stats[1] == '\0'));
}

inline const RuntimeConfig& get_config() noexcept {
    std::call_once(g_cfg_once, init_config);
    return g_cfg;
}

struct Telemetry {
    std::atomic<uint64_t> ok{0};
    std::atomic<uint64_t> gpu_ok{0};
    std::atomic<uint64_t> gpu_skin{0};
    std::atomic<uint64_t> gpu_bs{0};
    std::atomic<uint64_t> gpu_culled{0};
    std::atomic<uint64_t> gpu_lod{0};
    std::atomic<uint64_t> occ{0};
    std::atomic<uint64_t> alloc_fail{0};
    std::atomic<uint64_t> fb_unsup{0};
    std::atomic<uint64_t> fb_err{0};
    std::atomic<uint64_t> total_ns{0};
    std::atomic<uint64_t> top_fb_mask{0};
    std::atomic<uint64_t> top_cpu_mask{0};
    std::atomic<int64_t> next_report_ns{0};
    std::atomic<uint32_t> err_logs{0};
    std::once_flag banner_once;
};

Telemetry g_stats;

int64_t now_ns() noexcept {
    return std::chrono::duration_cast<std::chrono::nanoseconds>(
               std::chrono::steady_clock::now().time_since_epoch())
        .count();
}

void maybe_report_stats(bool force_time_check) noexcept {
    if (!force_time_check) {
        return;
    }
    const int64_t t = now_ns();
    int64_t next = g_stats.next_report_ns.load(std::memory_order_relaxed);
    if (next == 0) {
        int64_t expected = 0;
        g_stats.next_report_ns.compare_exchange_strong(expected, t + 2000000000LL, std::memory_order_relaxed);
        return;
    }
    if (t < next) {
        return;
    }
    if (!g_stats.next_report_ns.compare_exchange_strong(next, t + 2000000000LL, std::memory_order_relaxed)) {
        return;
    }

    const uint64_t ok = g_stats.ok.load(std::memory_order_relaxed);
    std::fprintf(stderr, "[edge-migrate] 35 %llu\n",
                 static_cast<unsigned long long>(g_stats.gpu_lod.load(std::memory_order_relaxed)));
    const uint64_t gok = g_stats.gpu_ok.load(std::memory_order_relaxed);
    const uint64_t gskin = g_stats.gpu_skin.load(std::memory_order_relaxed);
    const uint64_t gbs = g_stats.gpu_bs.load(std::memory_order_relaxed);
    const uint64_t gcul = g_stats.gpu_culled.load(std::memory_order_relaxed);
    const uint64_t occ = g_stats.occ.load(std::memory_order_relaxed);
    const uint64_t af = g_stats.alloc_fail.load(std::memory_order_relaxed);
    const uint64_t fu = g_stats.fb_unsup.load(std::memory_order_relaxed);
    const uint64_t fe = g_stats.fb_err.load(std::memory_order_relaxed);
    const uint64_t ns = g_stats.total_ns.load(std::memory_order_relaxed);
    const uint64_t handled = ok + occ + af;
    const double avg_us = handled ? (static_cast<double>(ns) / static_cast<double>(handled) / 1000.0) : 0.0;
    const uint64_t top_mask = g_stats.top_fb_mask.load(std::memory_order_relaxed);
    const uint64_t top_cpu_mask = g_stats.top_cpu_mask.load(std::memory_order_relaxed);

    std::fprintf(stderr,
                 "[edge-hle] ok=%llu (gpu=%llu skin=%llu bs=%llu cull=%llu) occ=%llu alloc_fail=%llu fb_unsup=%llu fb_err=%llu avg_us=%.2f top_fb_mask=0x%012llX top_cpu_mask=0x%012llX\n",
                 static_cast<unsigned long long>(ok),
                 static_cast<unsigned long long>(gok),
                 static_cast<unsigned long long>(gskin),
                 static_cast<unsigned long long>(gbs),
                 static_cast<unsigned long long>(gcul),
                 static_cast<unsigned long long>(occ),
                 static_cast<unsigned long long>(af),
                 static_cast<unsigned long long>(fu),
                 static_cast<unsigned long long>(fe),
                 avg_us,
                 static_cast<unsigned long long>(top_mask),
                 static_cast<unsigned long long>(top_cpu_mask));
    EdgeAabbDiag ad{};
    edge_hle_get_aabb_diag(&ad);
    std::fprintf(stderr,
                 "[edge-aabb] cul(t0=%llu w=%llu z=%llu xy=%llu) keep(in=%llu strad=%llu no_cull=%llu no_pos=%llu op9_ok=%llu op9_skip=%llu bad_q=%llu)\n",
                 static_cast<unsigned long long>(ad.cul_tris0),
                 static_cast<unsigned long long>(ad.cul_w),
                 static_cast<unsigned long long>(ad.cul_z),
                 static_cast<unsigned long long>(ad.cul_xy),
                 static_cast<unsigned long long>(ad.inside),
                 static_cast<unsigned long long>(ad.straddle_w),
                 static_cast<unsigned long long>(ad.no_cull),
                 static_cast<unsigned long long>(ad.no_pos),
                 static_cast<unsigned long long>(ad.op9_ok),
                 static_cast<unsigned long long>(ad.op9_skip),
                 static_cast<unsigned long long>(ad.bad_q));
}

inline bool spu_coh_range_has_reserved(uint32_t a0, uint32_t a1) noexcept {
    const unsigned char* bits = g_spu_coh_bits;
    if (!bits) {
        return false;
    }
    const uint32_t l0 = a0 >> SPU_COH_LINE_SHIFT;
    const uint32_t l1 = a1 >> SPU_COH_LINE_SHIFT;
    const uint32_t b0 = l0 >> 3;
    const uint32_t b1 = l1 >> 3;
    const uint8_t head_mask = static_cast<uint8_t>(0xFFu << (l0 & 7u));
    const uint8_t tail_mask = static_cast<uint8_t>(0xFFu >> (7u - (l1 & 7u)));
    if (b0 == b1) {
        return (bits[b0] & static_cast<uint8_t>(head_mask & tail_mask)) != 0u;
    }
    if ((bits[b0] & head_mask) != 0u) {
        return true;
    }
    uint32_t i = b0 + 1u;
    while (i + 8u <= b1) {
        uint64_t w;
        std::memcpy(&w, bits + i, 8u);
        if (w != 0ULL) {
            return true;
        }
        i += 8u;
    }
    while (i < b1) {
        if (bits[i] != 0u) {
            return true;
        }
        ++i;
    }
    return (bits[b1] & tail_mask) != 0u;
}

bool write_ea_coherent(spu_context* ctx, uint32_t ea, const void* src, uint32_t size) noexcept {
    if (size == 0u) {
        return true;
    }
    if (!mfc_ea_range_committed(ea, size)) {
        return false;
    }

    const uint32_t a0 = ea & ~127u;
    const uint32_t a1 = (ea + size - 1u) & ~127u;

    const bool span_reserved = spu_coh_range_has_reserved(a0, a1);
    if (span_reserved) {
        spu_lockline_lock();
        std::memcpy(vm_base + ea, src, size);
        for (uint32_t a = a0;; a += 128u) {
            if (spu_coh_is_reserved(a)) {
                spu_coh_notify_write_except(a, ctx);
            }
            if (a == a1) {
                break;
            }
        }
        spu_lockline_unlock();
    } else {
        std::memcpy(vm_base + ea, src, size);
        if (spu_coh_range_has_reserved(a0, a1)) {
            spu_lockline_lock();
            for (uint32_t a = a0;; a += 128u) {
                if (spu_coh_is_reserved(a)) {
                    spu_coh_notify_write_except(a, ctx);
                }
                if (a == a1) {
                    break;
                }
            }
            spu_lockline_unlock();
        }
    }

    if (g_spu_put_hook) {
        g_spu_put_hook(ea, size);
    }
    return true;
}

bool write_rsx_patch_coherent(spu_context* ctx, uint32_t ea, const void* src, uint32_t size) noexcept {
    if (size == 0u) {
        return true;
    }
    if (!mfc_ea_range_committed(ea, size)) {
        return false;
    }

    auto store_patch = [&]() noexcept {
        const auto* bytes = static_cast<const uint8_t*>(src);
        if (size > 4u && (ea & 3u) == 0u) {
            std::memcpy(vm_base + ea + 4u, bytes + 4u, size - 4u);
            uint32_t word0_le;
            std::memcpy(&word0_le, bytes, 4u);
            __atomic_store_n(reinterpret_cast<uint32_t*>(vm_base + ea), word0_le, __ATOMIC_RELEASE);
        } else if (size == 4u && (ea & 3u) == 0u) {
            uint32_t word0_le;
            std::memcpy(&word0_le, bytes, 4u);
            __atomic_store_n(reinterpret_cast<uint32_t*>(vm_base + ea), word0_le, __ATOMIC_RELEASE);
        } else {
            std::memcpy(vm_base + ea, bytes, size);
        }
    };

    const uint32_t a0 = ea & ~127u;
    const uint32_t a1 = (ea + size - 1u) & ~127u;

    const bool span_reserved = spu_coh_range_has_reserved(a0, a1);
    if (span_reserved) {
        spu_lockline_lock();
        store_patch();
        for (uint32_t a = a0;; a += 128u) {
            if (spu_coh_is_reserved(a)) {
                spu_coh_notify_write_except(a, ctx);
            }
            if (a == a1) {
                break;
            }
        }
        spu_lockline_unlock();
    } else {
        store_patch();
        if (spu_coh_range_has_reserved(a0, a1)) {
            spu_lockline_lock();
            for (uint32_t a = a0;; a += 128u) {
                if (spu_coh_is_reserved(a)) {
                    spu_coh_notify_write_except(a, ctx);
                }
                if (a == a1) {
                    break;
                }
            }
            spu_lockline_unlock();
        }
    }

    if (g_spu_put_hook) {
        g_spu_put_hook(ea, size);
    }
    return true;
}

struct RuntimeHostState {
    spu_context* ctx = nullptr;
    bool has_mutated_ram = false;
    bool op31_seen = false;
    bool ring_hdr_dirty = false;
    uint32_t ring_hdr_ea = 0;
    uint32_t ring_hdr_vals[4]{};
};

bool flush_pending_ring_hdr(RuntimeHostState* host) noexcept {
    if (!host->ring_hdr_dirty) {
        return true;
    }
    uint8_t ring_be[16];
    wr_be32(ring_be + 0,  host->ring_hdr_vals[0]);
    wr_be32(ring_be + 4,  host->ring_hdr_vals[1]);
    wr_be32(ring_be + 8,  host->ring_hdr_vals[2]);
    wr_be32(ring_be + 12, host->ring_hdr_vals[3]);
    host->ring_hdr_dirty = false;
    return write_ea_coherent(host->ctx, host->ring_hdr_ea, ring_be, 16u);
}

bool host_read_ea(void* user, uint32_t ea, void* dst, uint32_t size) noexcept {
    (void)user;
    if (size == 0u) {
        return true;
    }
    if (!mfc_ea_range_committed(ea, size)) {
        return false;
    }
    std::memcpy(dst, vm_base + ea, size);
    return true;
}

bool host_read_dma_list(void* user, const EdgeDmaListEntry* entries, uint32_t count, void* dst) noexcept {
    auto* out = static_cast<uint8_t*>(dst);
    for (uint32_t i = 0; i < count; ++i) {
        if (!host_read_ea(user, entries[i].ea, out, entries[i].size)) {
            return false;
        }
        out += entries[i].size;
    }
    return true;
}

bool host_write_ea(void* user, uint32_t ea, const void* src, uint32_t size) noexcept {
    auto* host = static_cast<RuntimeHostState*>(user);
    host->has_mutated_ram = true;
    return write_ea_coherent(host->ctx, ea, src, size);
}

bool host_reserve_ring(void* user, const EdgeRingReserveReq* req, EdgeRingReserveRes* out_res) noexcept {
    auto* host = static_cast<RuntimeHostState*>(user);
    const uint32_t aligned = (req->req_bytes + 127u) & ~127u;

    if (req->is_ring_mode != 0u) {
        if (req->ring_start_ea == 0u || req->ring_end_ea <= req->ring_start_ea ||
            aligned > (req->ring_end_ea - req->ring_start_ea) ||
            !mfc_ea_range_committed(req->ring_label_ea, 4u)) {
            out_res->alloc_ea = 0u;
            out_res->new_current_ea = req->ring_current_ea;
            return false;
        }

        const bool wrap = (static_cast<uint64_t>(req->ring_current_ea) + aligned) > req->ring_end_ea;
        const uint64_t cur_end = static_cast<uint64_t>(req->ring_current_ea) + aligned;
        const uint64_t wrap_end = static_cast<uint64_t>(req->ring_start_ea) + aligned;
        const auto* label_ptr = reinterpret_cast<const uint32_t*>(vm_base + req->ring_label_ea);

        uint32_t spins = 0;
        for (;;) {
            const uint32_t raw_le = __atomic_load_n(label_ptr, __ATOMIC_ACQUIRE);
            const uint32_t label = bswap32(raw_le);
            const bool blocked_cur = (label > req->ring_current_ea) && (static_cast<uint64_t>(label) <= cur_end);
            const bool blocked_wrap = wrap && (static_cast<uint64_t>(label) <= wrap_end);
            if (!blocked_cur && !blocked_wrap) {
                break;
            }
            if (host->ctx->stop_request) {
                out_res->alloc_ea = 0u;
                out_res->new_current_ea = req->ring_current_ea;
                return false;
            }
            ++spins;
            if (spins < 64u) {
                _mm_pause();
            } else if (spins < 256u) {
                std::this_thread::yield();
            } else {
                std::this_thread::sleep_for(std::chrono::microseconds(50));
            }
        }

        const uint32_t alloc_ea = wrap ? req->ring_start_ea : req->ring_current_ea;
        out_res->alloc_ea = alloc_ea;
        out_res->new_current_ea = alloc_ea + aligned;

        host->ring_hdr_dirty = true;
        host->ring_hdr_ea = req->ring_or_shared_ea + req->spu_id * 16u;
        host->ring_hdr_vals[0] = req->ring_start_ea;
        host->ring_hdr_vals[1] = req->ring_end_ea;
        host->ring_hdr_vals[2] = out_res->new_current_ea;
        host->ring_hdr_vals[3] = req->ring_label_ea;
        return true;
    }

    const uint32_t line_ea = req->ring_or_shared_ea & ~127u;
    if (!mfc_ea_range_committed(line_ea, 128u)) {
        out_res->alloc_ea = 0u;
        out_res->new_current_ea = 0u;
        return false;
    }

    host->has_mutated_ram = true;
    uint8_t* line = vm_base + line_ea;

    spu_lockline_lock();
    const uint32_t cur = rd_be32(line + 0u);
    const uint32_t end = rd_be32(line + 16u);
    if (cur <= end && aligned <= (end - cur)) {
        wr_be32(line + 0u, cur + aligned);
        spu_coh_notify_write(line_ea);
        spu_lockline_unlock();

        spu_taskset_line_committed(line_ea);
        if (g_spu_line_commit_hook) {
            g_spu_line_commit_hook(line_ea);
        }
        out_res->alloc_ea = cur;
        out_res->new_current_ea = cur + aligned;
        return true;
    }

    const uint32_t ovf = rd_be32(line + 0x20u);
    wr_be32(line + 0x20u, ovf + aligned);
    spu_coh_notify_write(line_ea);
    spu_lockline_unlock();

    spu_taskset_line_committed(line_ea);
    if (g_spu_line_commit_hook) {
        g_spu_line_commit_hook(line_ea);
    }
    out_res->alloc_ea = 0u;
    out_res->new_current_ea = cur;
    return false;
}

bool host_write_rsx_patch(void* user, uint32_t ea, const void* src, uint32_t size, bool is_tail) noexcept {
    auto* host = static_cast<RuntimeHostState*>(user);
    host->has_mutated_ram = true;
    if (is_tail && host->ring_hdr_dirty) {
        if (!flush_pending_ring_hdr(host)) {
            return false;
        }
    }
    return write_rsx_patch_coherent(host->ctx, ea, src, size);
}

void host_on_input_consumed(void* user) noexcept {
    auto* host = static_cast<RuntimeHostState*>(user);
    host->op31_seen = true;
}

void call_pm_fn(spu_context* ctx, uint32_t target_pc, uint32_t synthetic_ret_pc) noexcept {
    const int32_t saved_img = static_cast<int32_t>(ctx->image_id);
    const uint32_t saved_dr = ctx->drain_ret_pc;

    ctx->gpr[0]._u32[0] = synthetic_ret_pc;
    ctx->gpr[0]._u32[1] = 0u;
    ctx->gpr[0]._u32[2] = 0u;
    ctx->gpr[0]._u32[3] = 0u;

    ctx->drain_ret_pc = synthetic_ret_pc;
    ctx->pc = target_pc & SPU_LS_MASK;
    ctx->host_depth++;
    spu_indirect_branch(ctx);
    spu_drain_call(ctx, synthetic_ret_pc);
    ctx->host_depth--;

    ctx->drain_ret_pc = saved_dr;
    spu_img_restore(ctx, saved_img);
}

void run_op31_pm_callbacks(spu_context* ctx, uint32_t job_desc_lsa) noexcept {
    if (job_desc_lsa + 80u > SPU_LS_SIZE) {
        return;
    }
    const u128 saved_r0 = ctx->gpr[0];
    const u128 saved_r1 = ctx->gpr[1];
    const uint32_t saved_ie = ctx->int_enable;

    const uint32_t sp_new = (saved_r1._u32[0] - 32u) & SPU_LS_MASK;
    for (int i = 0; i < 4; ++i) {
        wr_be32(ctx->ls + ((sp_new + static_cast<uint32_t>(i) * 4u) & SPU_LS_MASK), saved_r1._u32[i]);
    }
    ctx->gpr[1]._u32[0] = sp_new;

    const uint32_t fn_release = rd_be32(ctx->ls + job_desc_lsa + 72u);
    const uint32_t fn_notify = rd_be32(ctx->ls + job_desc_lsa + 68u);

    ctx->int_enable = 0u;
    for (int i = 0; i < 4; ++i) {
        ctx->gpr[3]._u32[i] = 0u;
        ctx->gpr[4]._u32[i] = 1u;
        ctx->gpr[5]._u32[i] = 0u;
    }
    call_pm_fn(ctx, fn_release, 0x129A8u);
    ctx->int_enable = 1u;

    for (uint32_t i = 0; i < 4u; ++i) {
        wr_be32(ctx->ls + 0x14850u + i * 4u, 1u);
    }

    ctx->int_enable = 0u;
    call_pm_fn(ctx, fn_notify, 0x129D8u);
    ctx->int_enable = 1u;

    ctx->gpr[0] = saved_r0;
    ctx->gpr[1] = saved_r1;
    ctx->int_enable = saved_ie;
}

thread_local std::unique_ptr<EdgeWorkspace> tls_ws;

} // namespace

extern "C" int edge_hle_runtime_try_vm(spu_context* ctx) {
    if (!ctx || !vm_base) {
        return 0;
    }
    const RuntimeConfig& cfg = get_config();
    if (!cfg.enabled) {
        return 0;
    }

    std::call_once(g_stats.banner_once, []() {
        std::fprintf(stderr,
                     "[edge-hle] Phase 3 native AVX2/SSE engine active (Blendshapes + Multi-Stream + op34; EDGE_HLE=0 to disable, EDGE_HLE_STATS=1 for telemetry)\n");
    });

    const uint32_t edge_ctx_lsa = ctx->gpr[3]._u32[0] & SPU_LS_MASK;
    if (edge_ctx_lsa + 0x94u > SPU_LS_SIZE) {
        return 0;
    }
    const uint32_t input_base_lsa = rd_be32(ctx->ls + edge_ctx_lsa + 0x90u) & SPU_LS_MASK;
    const uint32_t job_desc_lsa = rd_be32(ctx->ls + 0x14840u) & SPU_LS_MASK;
    if (input_base_lsa + 4u > SPU_LS_SIZE || job_desc_lsa + 80u > SPU_LS_SIZE) {
        return 0;
    }

    const uint32_t spu_id = rd_be32(ctx->ls + job_desc_lsa);
    const uint32_t input_size = SPU_LS_SIZE - input_base_lsa;

    const uint64_t mask = edge_hle_scan_opcode_mask(ctx->ls + input_base_lsa, input_size);
    if (!edge_hle_can_handle(mask)) {
        g_stats.fb_unsup.fetch_add(1, std::memory_order_relaxed);
        g_stats.top_fb_mask.store(mask, std::memory_order_relaxed);
        maybe_report_stats(cfg.stats);
        return 0;
    }

    if (!tls_ws) {
        tls_ws = std::make_unique<EdgeWorkspace>();
    }

    EdgeJobInput job{};
    job.input_buf = ctx->ls + input_base_lsa;
    job.input_size = input_size;
    job.spu_id = spu_id;
    job.pre_scanned_mask = mask;

    RuntimeHostState host{};
    host.ctx = ctx;

    EdgeHostOps ops{};
    ops.user = &host;
    ops.read_ea = host_read_ea;
    ops.read_dma_list = host_read_dma_list;
    ops.write_ea = host_write_ea;
    ops.reserve_ring = host_reserve_ring;
    ops.write_rsx_patch = host_write_rsx_patch;
    ops.on_input_consumed = host_on_input_consumed;

    const int64_t t0 = cfg.stats ? now_ns() : 0;
    const EdgeJobResult res = edge_hle_run_job(&job, &ops, tls_ws.get());
    const int64_t dt = cfg.stats ? (now_ns() - t0) : 0;

    switch (res.status) {
    case EDGE_HLE_OK:
    case EDGE_HLE_OCCLUDED:
    case EDGE_HLE_ALLOC_FAILED: {
        flush_pending_ring_hdr(&host);
        if (host.op31_seen || (res.op_mask & (1ULL << 31)) != 0ULL) {
            run_op31_pm_callbacks(ctx, job_desc_lsa);
        }
        if (res.status == EDGE_HLE_OK) {
            g_stats.ok.fetch_add(1, std::memory_order_relaxed);
            if (res.gpu_offloaded) {
                g_stats.gpu_ok.fetch_add(1, std::memory_order_relaxed);
                if (res.gpu_lod) g_stats.gpu_lod.fetch_add(1, std::memory_order_relaxed);
                if (res.gpu_skinned) g_stats.gpu_skin.fetch_add(1, std::memory_order_relaxed);
                if (res.gpu_blended) g_stats.gpu_bs.fetch_add(1, std::memory_order_relaxed);
            } else {
                g_stats.top_cpu_mask.store(res.op_mask, std::memory_order_relaxed);
            }
            if (res.gpu_culled) g_stats.gpu_culled.fetch_add(1, std::memory_order_relaxed);
        } else if (res.status == EDGE_HLE_OCCLUDED) {
            g_stats.occ.fetch_add(1, std::memory_order_relaxed);
        } else {
            g_stats.alloc_fail.fetch_add(1, std::memory_order_relaxed);
        }
        if (cfg.stats) {
            g_stats.total_ns.fetch_add(static_cast<uint64_t>(dt), std::memory_order_relaxed);
            maybe_report_stats(true);
        }
        return 1;
    }
    case EDGE_HLE_UNSUPPORTED_OPCODE:
    case EDGE_HLE_ERROR:
    default: {
        if (!host.has_mutated_ram) {
            if (res.status == EDGE_HLE_UNSUPPORTED_OPCODE) {
                g_stats.fb_unsup.fetch_add(1, std::memory_order_relaxed);
                g_stats.top_fb_mask.store(res.op_mask, std::memory_order_relaxed);
            } else {
                g_stats.fb_err.fetch_add(1, std::memory_order_relaxed);
                g_stats.top_fb_mask.store(res.op_mask, std::memory_order_relaxed);
                const uint32_t n = g_stats.err_logs.fetch_add(1, std::memory_order_relaxed);
                if (n < 8u) {
                    std::fprintf(stderr,
                                 "[edge-hle] fallback on error (op_mask=0x%012llX op_count=%u op=%u flags=0x%02X info=0x%X)\n",
                                 static_cast<unsigned long long>(res.op_mask),
                                 res.op_count,
                                 res.err_op,
                                 res.err_flags,
                                 res.err_info);
                }
            }
            maybe_report_stats(cfg.stats);
            return 0;
        }

        // Defensive guard: if RAM was partially modified before error, complete SPU PM handoff rather than re-running.
        flush_pending_ring_hdr(&host);
        g_stats.fb_err.fetch_add(1, std::memory_order_relaxed);
        const uint32_t n = g_stats.err_logs.fetch_add(1, std::memory_order_relaxed);
        if (n < 8u) {
            std::fprintf(stderr,
                         "[edge-hle] post-commit error (op_mask=0x%012llX op_count=%u op=%u flags=0x%02X info=0x%X)\n",
                         static_cast<unsigned long long>(res.op_mask),
                         res.op_count,
                         res.err_op,
                         res.err_flags,
                         res.err_info);
        }
        if ((res.op_mask & (1ULL << 31)) != 0ULL) {
            run_op31_pm_callbacks(ctx, job_desc_lsa);
        }
        maybe_report_stats(cfg.stats);
        return 1;
    }
    }
}
