/*
 * ps3recomp game project -- entry point template.
 *
 * This is the runner. It boots a lifted title through the toolkit's PPU
 * scaffold: allocate the flat guest VM, load the PPU ELF named on the command
 * line, register the lifted function table and the HLE NID handlers, start a
 * frame clock, and dispatch the entry OPD.
 *
 * The scaffold does the work; nothing below reimplements it. ppu_load_elf,
 * ppu_recomp_register, ppu_hle_init, ppu_sysprx_register, ppu_fs_register,
 * lv2_init_syscalls and ppu_run all come from the toolkit, compiled into this
 * project from PS3RECOMP_DIR (see CMakeLists.txt). What is left here is the
 * part a port owns: which backend to present through, how the frame clock is
 * paced, and whatever diagnostics the title turns out to need.
 *
 * runtime/ppu/tests/boot_main.cpp in the toolkit is the same boot in its
 * fully-instrumented form -- crash filter, hang watchdog, guest-PC sampling
 * profiler. Read it when a boot goes wrong; copy from it what the title
 * needs. It is deliberately not what a fresh project starts with.
 *
 * The one part that IS duplicated from it is the frame clock below, because a
 * port is expected to change its pacing and a shared one would be the wrong
 * shape for that. It was copied faithfully, comments and all. If a pacing bug
 * is fixed in one of the two, look at the other.
 *
 * This builds on Windows, macOS and Linux. CI builds and runs it against the
 * boot smoke title on the last two, and compile-checks it against clang-cl on
 * the first (tools/check_ppu_scaffold.py).
 */

/* The lifter's generated header, which declares ppu_context and the function
 * table. It comes first: everything below is written against that struct. */
#include "ppu_recomp.h"

/* The Win32 names -- Sleep, GetTickCount64, CreateThread, InterlockedIncrement,
 * VirtualAlloc, the scalar typedefs -- from one place. On Windows this is a
 * passthrough to <windows.h>; off Windows the toolkit's shim supplies the same
 * names over pthreads and mmap, so the call sites below are written once. */
#include "win32_compat.h"

#include "port_extension.h"   /* optional build extensions (PORT_EXTENSIONS) */
#include "iso_vfs.h"
#include "cellPad.h"
#include "cellSaveData.h"
#include "src/savedata_picker_win32.h"

#ifdef _WIN32
#include <commdlg.h>
#include <shlobj.h>
#endif

#include <atomic>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifndef _WIN32
#include "guest_arena.h"   /* the 4 GB aligned guest arena, see alloc_guest_vm */
#endif

#if defined(__APPLE__)
#include <CoreFoundation/CoreFoundation.h>   /* the main thread's run loop, see run_guest */
#include <pthread.h>
#endif

#ifdef _WIN32
/* timeBeginPeriod: <windows.h> arrives with WIN32_LEAN_AND_MEAN set, which
 * excludes the multimedia timer API, so it is asked for by name -- and after
 * windows.h, since timeapi.h uses UINT. No shim exists off Windows because
 * there is nothing to shim: the 15.6 ms default timer granularity this works
 * around is a Windows problem. */
#include <timeapi.h>
#endif

/* ---------------------------------------------------------------------------
 * What the scaffold gives this file
 * -----------------------------------------------------------------------*/
extern "C" {
uint32_t ppu_load_elf(const char* path);      /* ELF -> guest RAM, returns entry OPD */
void     ppu_recomp_register(void);           /* generated: lifted table -> address map */
void     ppu_hle_init(void);                  /* firmware import NID -> HLE handler */
void     ppu_sysprx_register(void);           /* boot-critical CRT (sys_initialize_tls, ...) */
void     ppu_fs_register(void);               /* cellFs over the real game directory */
void     lv2_init_syscalls(void);             /* the lv2 syscall table */
int      ppu_run(uint32_t entry_opd, uint32_t stack_top);

/* This project's own: load whatever real system PRX modules the title needs
 * into guest RAM and register their exports. stubs.cpp has the empty version
 * a game with no lifted PRX wants. */
void     ps3_load_prx_modules(void);
void     mlb_register_stubs(void);
void     mlb16_online_ensure_local_server(const char* data_dir);
void     mlb16_online_register_hle(void);
void     cellGame_init_from_paramsfo(const char* sfo_path);

extern const char* ppu_vfs_root;              /* host dir the PS3 mount points map into */
void     ps3_host_quit(const char* why);      /* cellSysutil.c: REQUEST_EXITGAME, then exit 0 */

/* sys_ppu_thread.c: the main thread's stack, as sys_ppu_thread_get_stack_information
 * reports it. Left at 0 it names VM_STACK_BASE, the first created thread's stack. */
extern uint32_t g_ppu_main_stack_addr;
extern uint32_t g_ppu_main_stack_size;

/* The status the guest handed to sys_process_exit. A title that exits that way
 * never returns through ppu_run, so this is only read on the path where the
 * entry function unwound instead. */
extern int     g_sys_process_exit_called;
extern int32_t g_sys_process_exit_code;

/* Host-provided symbols the runtime and the HLE libraries link against. */
uint8_t* vm_base = nullptr;
extern uint32_t ppu_vm_size;                  /* ppu_loader.cpp: the OOB guard */

/* Guest-callback dispatch. g_ps3_guest_caller is the hook the HLE runtime
 * calls back into recompiled code through -- cellSysutil events and the GCM
 * vblank/flip handlers. ppu_guest_call does the OPD -> dispatch. */
typedef void (*ps3_guest_caller_fn)(uint32_t, uint64_t, uint64_t, uint64_t, uint64_t,
                                    uint64_t, uint64_t, uint64_t, uint64_t);
extern ps3_guest_caller_fn g_ps3_guest_caller;
uint64_t ppu_guest_call(uint32_t, uint64_t, uint64_t, uint64_t, uint64_t,
                        uint64_t, uint64_t, uint64_t, uint64_t);

/* The GCM half of the frame clock. */
void     cellGcmTickVBlank(void);
void     cellGcmTickFlip(void);
int      cellGcm_take_flip_pending(void);
int      cellGcm_begin_flip_present(void);
void     cellGcm_end_flip_present(void);
void     cellGcm_rsx_process_fifo(void);      /* drain get -> put */
void     cellGcm_fifo_kick_wait(unsigned ms); /* idle wait, woken by a kick */
unsigned cellGcm_flip_request_count(void);
extern void (*g_gcm_resync_diag_hook)(const char* why, uint32_t getoff, uint32_t put);
void     cellSpurs_diag_dump(const char* why, uint32_t getoff, uint32_t put);
extern void (*g_ps3_timebase_pre_hook)(void);
#ifdef _MSC_VER
extern __declspec(thread) ppu_context* g_active_ctx;
#else
extern __thread ppu_context* g_active_ctx;
#endif
}
void ps3_sampler_start(void);   /* ppu_loader.cpp (C++ linkage) */

/* ---------------------------------------------------------------------------
 * RSX present backend
 * -----------------------------------------------------------------------*/
/* D3D12 on Windows, Metal on Apple, and the null backend's headless software
 * path anywhere else -- the same selection runtime/host/host_posix.c and the
 * toolkit's boot harness make. All three expose the same three entry points,
 * so the frame clock below is backend-agnostic. */
#if defined(_WIN32)
extern "C" int  rsx_d3d12_backend_init(uint32_t w, uint32_t h, const char* title);
extern "C" void rsx_d3d12_backend_set_main_rt_readback_range(uint32_t io_offset, uint32_t bytes);
extern "C" void rsx_d3d12_backend_set_main_rt_sync_range(uint32_t io_offset, uint32_t bytes);
extern "C" void rsx_d3d12_backend_set_main_rt_sync_all(int enable);
extern "C" void rsx_d3d12_backend_present(void);
extern "C" int  rsx_d3d12_backend_pump_messages(void);
#  define rsx_backend_init    rsx_d3d12_backend_init
#  define rsx_backend_present rsx_d3d12_backend_present
#  define rsx_backend_pump    rsx_d3d12_backend_pump_messages
#  define RSX_BACKEND_NAME    "D3D12"
#elif defined(__APPLE__)
extern "C" int  rsx_metal_backend_init(uint32_t w, uint32_t h, const char* title);
extern "C" void rsx_metal_backend_present(void);
extern "C" int  rsx_metal_backend_pump_messages(void);
#  define rsx_backend_init    rsx_metal_backend_init
#  define rsx_backend_present rsx_metal_backend_present
#  define rsx_backend_pump    rsx_metal_backend_pump_messages
#  define RSX_BACKEND_NAME    "Metal"
#elif defined(PS3RECOMP_RSX_VULKAN)
extern "C" int  rsx_vulkan_backend_init(uint32_t w, uint32_t h, const char* title);
extern "C" void rsx_vulkan_backend_present(void);
extern "C" int  rsx_vulkan_backend_pump_messages(void);
#  define rsx_backend_init    rsx_vulkan_backend_init
#  define rsx_backend_present rsx_vulkan_backend_present
#  define rsx_backend_pump    rsx_vulkan_backend_pump_messages
#  define RSX_BACKEND_NAME    "Vulkan"
#else
extern "C" int  rsx_null_backend_init(uint32_t w, uint32_t h, const char* title);
extern "C" void rsx_null_backend_present(void);
extern "C" int  rsx_null_backend_pump_messages(void);
#  define rsx_backend_init    rsx_null_backend_init
#  define rsx_backend_present rsx_null_backend_present
#  define rsx_backend_pump    rsx_null_backend_pump_messages
#  define RSX_BACKEND_NAME    "null (headless software)"
#endif

/* ---------------------------------------------------------------------------
 * Configuration
 * -----------------------------------------------------------------------*/
/* The flat VM must span every region the PS3 memory map uses, not just the
 * game image: sys_ppu_thread_create puts thread stacks at 0xD0000000, so a
 * smaller arena makes every spawned thread's stack access out of bounds. */
#define VM_SIZE       0x100010000ull   /* the full 32-bit guest space + a 64K guard */
#define STACK_TOP     0x0FF00000u      /* main-thread stack, below the 0x10000000 segment */
#define STACK_SIZE    0x00100000u      /* what the main thread is told it has */
#define WINDOW_WIDTH  1280
#define WINDOW_HEIGHT 720

/* ---------------------------------------------------------------------------
 * Frame clock
 * -----------------------------------------------------------------------*/
/* On real hardware the RSX raises a vblank interrupt about 60 times a second
 * and that is what drives the game's frame loop. With no RSX it is synthesized
 * here: a host thread calls cellGcmTickVBlank/TickFlip, which invoke the
 * handlers the guest registered, and drains the GCM FIFO. Without this the
 * title initialises, registers its handlers and then waits forever.
 *
 * The ticks are driven off real elapsed time rather than off how long present()
 * took. A hidden or occluded window makes present block hard, and pacing the
 * ticks behind it paces the whole game behind it. */
static volatile LONG g_frames_presented = 0;

/* Frames handed to the backend at a guest FLIP boundary -- one per frame the
 * guest actually finished. The presents made before the guest's first flip, so
 * a fresh window is not left blank through a long boot, carry no guest frame
 * and are deliberately not counted. */
extern "C" unsigned ppu_boot_frames_presented(void)
{
    return (unsigned)g_frames_presented;
}

static void present_guest_frame(void)
{
    rsx_backend_present();
    /* This thread increments and guest threads read, so interlocked rather
     * than a volatile ++, which on arm64 is neither atomic nor a fence. */
    InterlockedIncrement(&g_frames_presented);
    cellGcm_end_flip_present();
}

static HANDLE g_rsx_ready_evt = NULL;
static int    g_rsx_ok = 0;

#ifdef _WIN32
struct FindD3D12WindowCtx {
    HWND hwnd;
};

static BOOL CALLBACK find_d3d12_window_cb(HWND hwnd, LPARAM lp)
{
    char cls[64] = {};
    if (GetClassNameA(hwnd, cls, sizeof(cls)) > 0 && strcmp(cls, "ps3recomp_d3d12") == 0) {
        ((FindD3D12WindowCtx*)lp)->hwnd = hwnd;
        return FALSE;
    }
    return TRUE;
}

static void apply_window_resolution_win32(void)
{
    const char* fs_env = getenv("PS3_FULLSCREEN");
    const char* w_env  = getenv("PS3_WINDOW_WIDTH");
    const char* h_env  = getenv("PS3_WINDOW_HEIGHT");
    int fullscreen = (fs_env && atoi(fs_env) != 0) ? 1 : 0;
    int req_w = w_env ? atoi(w_env) : 0;
    int req_h = h_env ? atoi(h_env) : 0;
    if (!fullscreen && (req_w <= 0 || req_h <= 0))
        return;

    FindD3D12WindowCtx ctx = { NULL };
    EnumThreadWindows(GetCurrentThreadId(), find_d3d12_window_cb, (LPARAM)&ctx);
    if (!ctx.hwnd) return;

    HMONITOR mon = MonitorFromWindow(ctx.hwnd, MONITOR_DEFAULTTONEAREST);
    MONITORINFO mi = {};
    mi.cbSize = sizeof(mi);
    if (!GetMonitorInfoA(mon, &mi)) return;

    if (fullscreen) {
        LONG_PTR style = GetWindowLongPtrA(ctx.hwnd, GWL_STYLE);
        style = (style & ~(LONG_PTR)WS_OVERLAPPEDWINDOW) | WS_POPUP | WS_VISIBLE;
        SetWindowLongPtrA(ctx.hwnd, GWL_STYLE, style);
        int mw = mi.rcMonitor.right  - mi.rcMonitor.left;
        int mh = mi.rcMonitor.bottom - mi.rcMonitor.top;
        SetWindowPos(ctx.hwnd, HWND_TOP, mi.rcMonitor.left, mi.rcMonitor.top, mw, mh,
                     SWP_FRAMECHANGED | SWP_NOACTIVATE);
        return;
    }

    RECT cur_rc = {};
    if (GetClientRect(ctx.hwnd, &cur_rc) &&
        (cur_rc.right - cur_rc.left) == req_w &&
        (cur_rc.bottom - cur_rc.top) == req_h)
        return;

    RECT wr = { 0, 0, (LONG)req_w, (LONG)req_h };
    DWORD style   = (DWORD)GetWindowLongPtrA(ctx.hwnd, GWL_STYLE);
    DWORD exstyle = (DWORD)GetWindowLongPtrA(ctx.hwnd, GWL_EXSTYLE);
    AdjustWindowRectEx(&wr, style, FALSE, exstyle);
    int ww = wr.right - wr.left;
    int wh = wr.bottom - wr.top;
    int work_w = mi.rcWork.right  - mi.rcWork.left;
    int work_h = mi.rcWork.bottom - mi.rcWork.top;
    int x = mi.rcWork.left + (work_w - ww) / 2;
    int y = mi.rcWork.top  + (work_h - wh) / 2;
    if (y < mi.rcWork.top) y = mi.rcWork.top;
    SetWindowPos(ctx.hwnd, NULL, x, y, ww, wh, SWP_NOZORDER | SWP_NOACTIVATE);
}
#endif

static DWORD WINAPI frame_clock(LPVOID)
{
    const char* title = getenv("PS3_TITLE");
    if (!title || !*title) title = "MLB The Show 16";

    fprintf(stderr, "[rsx] initializing %s backend...\n", RSX_BACKEND_NAME);
    fflush(stderr);
    int rsx_ok = (rsx_backend_init(WINDOW_WIDTH, WINDOW_HEIGHT, title) == 0);
#ifdef _WIN32
    if (rsx_ok) apply_window_resolution_win32();
#endif
    g_rsx_ok = rsx_ok;
    if (g_rsx_ready_evt) SetEvent(g_rsx_ready_evt);
    fprintf(stderr, "[rsx] %s backend init %s\n", RSX_BACKEND_NAME,
            rsx_ok ? "OK -- window open" : "FAILED");
    fflush(stderr);

    unsigned  last_flip = 0;
    LARGE_INTEGER qpc_freq = {}, qpc_start = {};
    QueryPerformanceFrequency(&qpc_freq);
    QueryPerformanceCounter(&qpc_start);
    const LONGLONG freq = qpc_freq.QuadPart > 0 ? qpc_freq.QuadPart : 10000000LL;
    LONGLONG tick_idx = 0;

    for (;;) {
        /* Wait on the FIFO kick event, not a flat Sleep(4): the runtime
         * signals it when the guest needs the walker now (a dry fence queue,
         * a ring recycle, and, opted in, an SPU write of put). Nothing kicks:
         * 1 ms idle wait via timeBeginPeriod(1). GCM_FIFO_KICK=0 restores plain sleep. */
        cellGcm_fifo_kick_wait(1);
        LARGE_INTEGER qpc_now;
        QueryPerformanceCounter(&qpc_now);
        LONGLONG next_tick = qpc_start.QuadPart + (tick_idx * freq) / 60;

        int fired = 0;
        while (qpc_now.QuadPart >= next_tick && fired < 240) {
            cellGcmTickVBlank();
            /* Present a pending flip BEFORE draining any further. The flip
             * fires at a get==put frame boundary on the guest thread, so the
             * batch held right now is exactly the completed frame; presenting
             * after the drain races the guest's next-frame writes and shows a
             * mixed one. */
            if (rsx_ok && cellGcm_begin_flip_present()) {
                present_guest_frame();
                last_flip = cellGcm_flip_request_count();
            }
            cellGcmTickFlip();
            /* Drain the FIFO every tick. This is what writes the RSX sync-fence
             * labels the game's per-frame logic blocks on, so it has to keep
             * advancing at 60 Hz even while present() throttles. */
            if (rsx_ok) cellGcm_rsx_process_fifo();
            tick_idx++;
            next_tick = qpc_start.QuadPart + (tick_idx * freq) / 60;
            fired++;
        }
        if (fired >= 240) { qpc_start = qpc_now; tick_idx = 0; }   /* fell too far behind -- resync */
        if (auto poll = port_extension()->frame_poll) poll();

        /* Drain at the outer cadence too, not only on the 16 ms tick: titles
         * fence every render pass on a label the drain writes, and one wave of
         * those at 16 ms apiece paces the guest into single-figure frame rates.
         * The real RSX writes them in microseconds. */
        if (rsx_ok) {
            if (cellGcm_begin_flip_present()) {
                present_guest_frame();
                last_flip = cellGcm_flip_request_count();
            }
            cellGcm_rsx_process_fifo();

            if (rsx_backend_pump() != 0) {
                rsx_ok = 0;              /* window closed */
                /* ...so quit, as the console's Quit Game does, instead of
                 * leaving the game running with no window. */
                ps3_host_quit("window closed");
                continue;
            }
            /* Present on a guest flip. A present on a fixed clock can catch the
             * drain mid-frame and flash a partial one. Before the first flip
             * present freely, so the window is not blank during boot. */
            unsigned fc = cellGcm_flip_request_count();
            if (fc != last_flip) {
                (void)cellGcm_begin_flip_present();
                present_guest_frame();
                last_flip = fc;
            } else if (fc == 0) {
                rsx_backend_present();
            }
        }
    }
    return 0;
}

/* ---------------------------------------------------------------------------
 * VFS root
 * -----------------------------------------------------------------------*/
/* Derive the directory holding PS3_GAME from the EBOOT path
 * <root>/PS3_GAME/USRDIR/EBOOT.elf -> <root>. $PS3_VFS_ROOT overrides. */
static char s_vfs_root[1024];

static void derive_vfs_root(const char* eboot)
{
    const char* env = getenv("PS3_VFS_ROOT");
    if (env && *env) { ppu_vfs_root = env; return; }

    strncpy(s_vfs_root, eboot, sizeof s_vfs_root - 1);
    for (char* p = s_vfs_root; *p; p++) if (*p == '\\') *p = '/';
    /* strip EBOOT.elf, USRDIR and PS3_GAME */
    for (int i = 0; i < 3; i++) { char* s = strrchr(s_vfs_root, '/'); if (s) *s = 0; }
    if (!s_vfs_root[0]) strcpy(s_vfs_root, ".");
    ppu_vfs_root = s_vfs_root;
}

/* ---------------------------------------------------------------------------
 * Guest VM
 * -----------------------------------------------------------------------*/
#ifdef _WIN32
/* Demand-paging for the flat VM: reserve the whole 4 GB guest space, which
 * costs no commit, and commit each 64 KB page on first access. Every 32-bit
 * guest offset is then valid, so a garbage guest pointer reads zero instead of
 * killing the process. Faults outside the arena fall through untouched. */
static LONG WINAPI vm_commit_veh(EXCEPTION_POINTERS* ep)
{
    if (ep->ExceptionRecord->ExceptionCode == EXCEPTION_ACCESS_VIOLATION) {
        ULONG_PTR fault = ep->ExceptionRecord->ExceptionInformation[1];
        uintptr_t base  = (uintptr_t)vm_base;
        if (vm_base && fault >= base && fault < base + VM_SIZE) {
            void* page = (void*)(fault & ~(uintptr_t)0xFFFF);
            if (VirtualAlloc(page, 0x10000, MEM_COMMIT, PAGE_READWRITE))
                return EXCEPTION_CONTINUE_EXECUTION;
        }
    }
    return EXCEPTION_CONTINUE_SEARCH;
}
#endif

static bool alloc_guest_vm(void)
{
#ifdef _WIN32
    AddVectoredExceptionHandler(1, vm_commit_veh);
    vm_base = (uint8_t*)VirtualAlloc(NULL, VM_SIZE, MEM_RESERVE, PAGE_READWRITE);
    ppu_vm_size = 0;              /* the whole space is backed; no OOB guard needed */
#else
    /* No vectored exception handlers off Windows, so the arena is mapped up
     * front and lazily backed by the OS: only pages the title touches cost
     * anything. It spans the whole 32-bit space plus the guard, as on Windows.
     * It used to stop below 0xE0000000, but the raw SPU windows (local store
     * and problem-state registers, runtime/spu/spu_raw.c) live from there up.
     * Every load and store a title made into one was reported as an
     * out-of-bounds access and dropped, so a raw SPU was never loaded or
     * started, and sys_raw_spu_create, which clears the registers through
     * vm_base directly, wrote past the end of the mapping. With the whole
     * space backed, ppu_vm_size 0 also gives the loader's bounds check the
     * one-compare fast path Windows already has.
     *
     * mmap, not calloc: vm_commit() hands vm_base + addr to mprotect, which
     * takes page-aligned addresses only. glibc serves an allocation this big
     * from its own mmap chunk and returns a pointer 16 bytes past the page
     * start, so every commit failed with EINVAL and sys_memory_allocate
     * answered ENOMEM to every call. And 4 GB aligned, not merely page
     * aligned: the HLE recovers guest addresses by truncating host pointers
     * to 32 bits, as vm_init() guarantees for the toolkit's own arena (see
     * guest_arena.h). */
    vm_base = guest_arena_map(VM_SIZE);
    ppu_vm_size = 0;              /* the whole space is backed; no OOB guard needed */
    if (vm_base && ((uintptr_t)vm_base & 0xFFFFFFFFu)) {
        fprintf(stderr, "guest arena at %p is not 4 GB aligned\n", (void*)vm_base);
        guest_arena_unmap(vm_base, VM_SIZE);
        vm_base = nullptr;
    }
#endif
    return vm_base != nullptr;
}

static void disable_mlb16_depth_of_field()
{
    const char* depth_of_field = getenv("MLB16_DEPTH_OF_FIELD");
    if (depth_of_field && strcmp(depth_of_field, "1") == 0)
        return;

    // BCUS01089 v01.00 has four variants of the fullscreen depth-of-field
    // shader. Replace the final blend with MOV H0, R2 (R3 in the last
    // variant), which exports the original scene color sampled from unit 0.
    // RSX instruction words are stored with their 16-bit halves swapped.
    struct FragmentExport {
        uint32_t address;
        uint32_t original[4];
        uint32_t sharp_color_source;
    };
    static constexpr FragmentExport exports[] = {
        {0x01111F70, {0x1E810440, 0x01041C9C, 0xC9000021, 0xC8080001}, 0xC8081C9D},
        {0x01112330, {0x1E810440, 0x01041C9C, 0xC9000021, 0xC8080001}, 0xC8081C9D},
        {0x011126F0, {0x1E810440, 0x01041C9C, 0xC9000021, 0xC8080001}, 0xC8081C9D},
        {0x01112BC0, {0x1E810440, 0x01081C9C, 0xC9040021, 0xC9000001}, 0xC80C1C9D},
    };

    for (const auto& shader : exports) {
        for (uint32_t word = 0; word < 4; ++word) {
            if (vm_read32(shader.address + word * 4) != shader.original[word])
                return;
        }
    }
    for (const auto& shader : exports) {
        vm_write32(shader.address,      0x1E810140);
        vm_write32(shader.address + 4,  shader.sharp_color_source);
        vm_write32(shader.address + 8,  0xC8000001);
        vm_write32(shader.address + 12, 0xC8000001);
    }
    printf("[video] Cinematic depth of field disabled\n");
}

static void mlb16_menu_60fps_hook()
{
    ppu_context* ctx = g_active_ctx;
    if (!ctx || ctx->gpr[31] != ctx->gpr[1] + 0x70)
        return;

    const uint32_t caller_lr = (uint32_t)vm_read64(ctx->gpr[1] + 0xE0);
    // Keep menus, front-end, fades, and loading/modal loops at 60 FPS while
    // leaving in-game gameplay loops (0x002EC6BC, 0x004FBA14, 0x00940690) unlocked.
    if (caller_lr != 0x0008A6F8u &&
        caller_lr != 0x0005E794u &&
        caller_lr != 0x002AAA58u &&
        caller_lr != 0x006736ACu) {
        return;
    }

#ifdef _WIN32
    static LARGE_INTEGER s_qpc_freq = {};
    static LONGLONG s_next_qpc = 0;
    static HANDLE s_timer = NULL;
    if (s_qpc_freq.QuadPart == 0) {
        QueryPerformanceFrequency(&s_qpc_freq);
        s_timer = CreateWaitableTimerExW(NULL, NULL, CREATE_WAITABLE_TIMER_HIGH_RESOLUTION, TIMER_ALL_ACCESS);
        if (!s_timer)
            s_timer = CreateWaitableTimerW(NULL, TRUE, NULL);
    }
    const LONGLONG period_qpc = s_qpc_freq.QuadPart / 60;
    LARGE_INTEGER now;
    QueryPerformanceCounter(&now);
    if (s_next_qpc == 0 || now.QuadPart - s_next_qpc > period_qpc * 2) {
        s_next_qpc = now.QuadPart + period_qpc;
        return;
    }
    while (now.QuadPart < s_next_qpc) {
        const LONGLONG rem_qpc = s_next_qpc - now.QuadPart;
        const LONGLONG rem_us = (rem_qpc * 1000000LL) / s_qpc_freq.QuadPart;
        if (rem_us > 1500 && s_timer) {
            LARGE_INTEGER due;
            due.QuadPart = -((rem_us - 500) * 10LL);
            SetWaitableTimer(s_timer, &due, 0, NULL, NULL, FALSE);
            WaitForSingleObject(s_timer, INFINITE);
        } else if (rem_us > 2000) {
            Sleep(1);
        } else {
            SwitchToThread();
        }
        QueryPerformanceCounter(&now);
    }
    s_next_qpc += period_qpc;
#endif
}

static void unlock_mlb16_frame_limiter()
{
    const char* pacing = getenv("PS3RECOMP_GCM_FLIP_PACING");
    if (!pacing || (strcmp(pacing, "unlimited") != 0 &&
                    strcmp(pacing, "unlocked") != 0 &&
                    strcmp(pacing, "off") != 0 &&
                    strcmp(pacing, "none") != 0)) {
        return;
    }

    // BCUS01089 v01.00 func_0005F120 private literal pool (0x0005F0D0..0x0005F118).
    // 0x0005F0E0 (1000000.0f) converts the target frame duration to microseconds
    // exclusively for the sys_timer_usleep wait loop (loc_0005F2A4..loc_0005F310).
    // 0x0005F0D0 (1/60s) and 0x0005F10C (59.999996f) quantize and floor the
    // global frame dt written to 0x01110228. Leaving them at 60 Hz forces
    // dt >= 1/60s above 60 FPS, accelerating simulation proportionally to FPS/60.
    // Switch the quantization grid to an exact power-of-two 8192 Hz so float32
    // rounding error is zero and remainder carryover in 0x0111022C stays exact.
    static constexpr uint32_t pool_lo_base = 0x0005F0D0u;
    static constexpr uint32_t expected_lo[5] = {
        0x3C888889u, /* 1/60f */
        0x3F800000u, /* 1.0f */
        0x3A5A740Fu, /* 0.05/60f */
        0x00000000u, /* 0.0f */
        0x49742400u, /* 1000000.0f */
    };
    static constexpr uint32_t pool_hi_base = 0x0005F108u;
    static constexpr uint32_t expected_hi[5] = {
        0x358637BDu, /* 1e-6f */
        0x426FFFFFu, /* 59.999996f */
        0xBA5A740Fu, /* -0.05/60f */
        0x3E800000u, /* 0.25f */
        0x3F99999Au, /* 1.2f */
    };
    for (uint32_t i = 0; i < 5; ++i) {
        if (vm_read32(pool_lo_base + i * 4u) != expected_lo[i])
            return;
        if (vm_read32(pool_hi_base + i * 4u) != expected_hi[i])
            return;
    }
    vm_write32(0x0005F0D0u, 0x39000000u); /* 1.0f / 8192.0f */
    vm_write32(0x0005F0E0u, 0x00000000u); /* 0.0f (skip sleep wait loop) */
    vm_write32(0x0005F10Cu, 0x46000000u); /* 8192.0f */
    g_ps3_timebase_pre_hook = mlb16_menu_60fps_hook;
    printf("[video] Guest 60 FPS frame limiter disabled for gameplay (menus capped at 60 FPS, dt grid -> 8192 Hz)\n");
}

/* ---------------------------------------------------------------------------
 * Main
 * -----------------------------------------------------------------------*/
static void harness_guest_caller(uint32_t opd, uint64_t a0, uint64_t a1,
                                 uint64_t a2, uint64_t a3, uint64_t a4,
                                 uint64_t a5, uint64_t a6, uint64_t a7)
{
    ppu_guest_call(opd, a0, a1, a2, a3, a4, a5, a6, a7);
}

/* ---------------------------------------------------------------------------
 * Running the guest
 * -----------------------------------------------------------------------*/
#if defined(__APPLE__)
/* AppKit only runs on the process's main thread. The Metal backend creates
 * its window and pumps its events with dispatch_sync onto the main queue
 * when it is called from any other thread, as it is from the frame clock.
 * With the guest on the main thread nothing ever serviced that queue: the
 * frame clock blocked in its first rsx_backend_init, no vblank or flip was
 * ever delivered and the FIFO never drained. A title that waits for a flip
 * hangs there. So the guest runs on a thread of its own, with the same
 * 256 MB host stack every guest thread gets (sys_ppu_thread.c), and the
 * main thread turns the run loop until ppu_run returns. Headless runs never
 * touch the main queue, which is why CI does not see the difference. */
struct guest_run { uint32_t entry, stack_top; int rc; volatile int done; };

static void* guest_thread(void* arg)
{
    guest_run* g = (guest_run*)arg;
    g->rc = ppu_run(g->entry, g->stack_top);
    __atomic_store_n(&g->done, 1, __ATOMIC_RELEASE);
    CFRunLoopStop(CFRunLoopGetMain());
    return nullptr;
}

static int run_guest(uint32_t entry, uint32_t stack_top)
{
    static guest_run g;
    g.entry = entry; g.stack_top = stack_top; g.rc = 0; g.done = 0;
    pthread_attr_t attr;
    pthread_attr_init(&attr);
    pthread_attr_setstacksize(&attr, 256u * 1024u * 1024u);
    pthread_t th;
    int err = pthread_create(&th, &attr, guest_thread, &g);
    pthread_attr_destroy(&attr);
    if (err != 0) {
        fprintf(stderr, "[boot] could not start the guest thread (%d)\n", err);
        return -1;
    }
    /* Short slices: CFRunLoopStop only ends a run that is already going. */
    while (!__atomic_load_n(&g.done, __ATOMIC_ACQUIRE))
        CFRunLoopRunInMode(kCFRunLoopDefaultMode, 0.05, false);
    pthread_join(th, nullptr);
    return g.rc;
}
#else
static int run_guest(uint32_t entry, uint32_t stack_top) { return ppu_run(entry, stack_top); }
#endif

/* Registered with atexit when an extension has a stop callback; the flag keeps
 * it to one call even if exit is reached twice. */
static void port_extension_stop_once(void)
{
    static std::atomic<bool> stopped{false};
    if (stopped.exchange(true)) return;
    if (auto stop = port_extension()->stop) stop();
}

#ifdef _WIN32
static bool file_exists_win32(const char* p)
{
    if (!p || !*p) return false;
    DWORD attr = GetFileAttributesA(p);
    return (attr != INVALID_FILE_ATTRIBUTES) && !(attr & FILE_ATTRIBUTE_DIRECTORY);
}

static bool dir_exists_win32(const char* p)
{
    if (!p || !*p) return false;
    DWORD attr = GetFileAttributesA(p);
    return (attr != INVALID_FILE_ATTRIBUTES) && (attr & FILE_ATTRIBUTE_DIRECTORY);
}

static bool pick_file_dialog(const char* title, const char* filter, char* out, DWORD out_cap)
{
    HMODULE hComdlg = LoadLibraryA("comdlg32.dll");
    if (!hComdlg) return false;
    typedef BOOL (WINAPI *PFN_GetOpenFileNameA)(LPOPENFILENAMEA);
    auto pGetOpenFileNameA = reinterpret_cast<PFN_GetOpenFileNameA>(
        reinterpret_cast<void*>(GetProcAddress(hComdlg, "GetOpenFileNameA")));
    if (!pGetOpenFileNameA) return false;

    out[0] = '\0';
    OPENFILENAMEA ofn = {};
    ofn.lStructSize = sizeof(ofn);
    ofn.lpstrFilter = filter;
    ofn.lpstrFile   = out;
    ofn.nMaxFile    = out_cap;
    ofn.lpstrTitle  = title;
    ofn.Flags       = OFN_FILEMUSTEXIST | OFN_PATHMUSTEXIST | OFN_NOCHANGEDIR;
    return pGetOpenFileNameA(&ofn) != FALSE;
}

static bool pick_folder_dialog(const char* title, char* out, DWORD out_cap)
{
    HMODULE hShell = LoadLibraryA("shell32.dll");
    HMODULE hOle   = LoadLibraryA("ole32.dll");
    if (!hShell || !hOle) return false;

    typedef LPITEMIDLIST (WINAPI *PFN_SHBrowseForFolderA)(LPBROWSEINFOA);
    typedef BOOL         (WINAPI *PFN_SHGetPathFromIDListA)(LPCITEMIDLIST, LPSTR);
    typedef HRESULT      (WINAPI *PFN_CoInitializeEx)(LPVOID, DWORD);
    typedef void         (WINAPI *PFN_CoTaskMemFree)(LPVOID);

    auto pSHBrowseForFolderA   = reinterpret_cast<PFN_SHBrowseForFolderA>(reinterpret_cast<void*>(GetProcAddress(hShell, "SHBrowseForFolderA")));
    auto pSHGetPathFromIDListA = reinterpret_cast<PFN_SHGetPathFromIDListA>(reinterpret_cast<void*>(GetProcAddress(hShell, "SHGetPathFromIDListA")));
    auto pCoInitializeEx       = reinterpret_cast<PFN_CoInitializeEx>(reinterpret_cast<void*>(GetProcAddress(hOle, "CoInitializeEx")));
    auto pCoTaskMemFree        = reinterpret_cast<PFN_CoTaskMemFree>(reinterpret_cast<void*>(GetProcAddress(hOle, "CoTaskMemFree")));
    if (!pSHBrowseForFolderA || !pSHGetPathFromIDListA) return false;

    if (pCoInitializeEx) pCoInitializeEx(NULL, COINIT_APARTMENTTHREADED);

    out[0] = '\0';
    BROWSEINFOA bi = {};
    bi.lpszTitle = title;
    bi.ulFlags   = BIF_RETURNONLYFSDIRS | BIF_NEWDIALOGSTYLE | BIF_NONEWFOLDERBUTTON;
    LPITEMIDLIST pidl = pSHBrowseForFolderA(&bi);
    if (!pidl) return false;

    char buf[MAX_PATH] = {};
    BOOL ok = pSHGetPathFromIDListA(pidl, buf);
    if (pCoTaskMemFree) pCoTaskMemFree(pidl);
    if (!ok || !buf[0]) return false;
    snprintf(out, out_cap, "%s", buf);
    return true;
}

/* Normalize either <root> (containing PS3_GAME/) or <root>/PS3_GAME -> <root>. */
static void normalize_dump_root(char* path, size_t cap)
{
    size_t len = strlen(path);
    while (len > 3 && (path[len - 1] == '\\' || path[len - 1] == '/')) path[--len] = '\0';

    char probe[MAX_PATH] = {};
    snprintf(probe, sizeof(probe), "%s\\PS3_GAME", path);
    if (dir_exists_win32(probe)) return;

    const char* tail = (len >= 8) ? (path + len - 8) : nullptr;
    if (tail && _stricmp(tail, "PS3_GAME") == 0 && (len == 8 || path[len - 9] == '\\' || path[len - 9] == '/')) {
        if (len == 8) snprintf(path, cap, ".");
        else if (len == 9 || (len == 11 && path[1] == ':')) path[len - 8] = '\0';
        else path[len - 9] = '\0';
    }
}

static void read_dkey_sidecar(const char* iso_path, char* out_dkey, size_t out_cap)
{
    char sidecar[MAX_PATH] = {};
    snprintf(sidecar, sizeof(sidecar), "%s", iso_path);
    char* dot = strrchr(sidecar, '.');
    if (dot) snprintf(dot, sizeof(sidecar) - (size_t)(dot - sidecar), ".dkey");
    else     strncat(sidecar, ".dkey", sizeof(sidecar) - strlen(sidecar) - 1);

    FILE* f = fopen(sidecar, "rb");
    if (!f) return;
    char buf[128] = {};
    size_t n = fread(buf, 1, sizeof(buf) - 1, f);
    fclose(f);
    size_t j = 0;
    for (size_t i = 0; i < n && j < 32 && j + 1 < out_cap; i++) {
        char c = buf[i];
        if ((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f') || (c >= 'A' && c <= 'F'))
            out_dkey[j++] = c;
    }
    out_dkey[j] = '\0';
}

static char g_dump_sfo_path[MAX_PATH] = "vfs/PS3_GAME/PARAM.SFO";

static bool parse_resolution_arg_win32(const char* val, char* out_w, size_t wcap, char* out_h, size_t hcap)
{
    if (!val || !*val) return false;
    if (_stricmp(val, "720p") == 0)  { snprintf(out_w, wcap, "1280"); snprintf(out_h, hcap, "720");  return true; }
    if (_stricmp(val, "900p") == 0)  { snprintf(out_w, wcap, "1600"); snprintf(out_h, hcap, "900");  return true; }
    if (_stricmp(val, "1080p") == 0) { snprintf(out_w, wcap, "1920"); snprintf(out_h, hcap, "1080"); return true; }
    if (_stricmp(val, "1440p") == 0) { snprintf(out_w, wcap, "2560"); snprintf(out_h, hcap, "1440"); return true; }
    if (_stricmp(val, "4k") == 0 || _stricmp(val, "2160p") == 0) {
        snprintf(out_w, wcap, "3840"); snprintf(out_h, hcap, "2160"); return true;
    }
    const char* x = strchr(val, 'x');
    if (!x) x = strchr(val, 'X');
    if (x && x > val && *(x + 1)) {
        int w = atoi(val);
        int h = atoi(x + 1);
        if (w >= 320 && w <= 7680 && h >= 240 && h <= 4320) {
            snprintf(out_w, wcap, "%d", w);
            snprintf(out_h, hcap, "%d", h);
            return true;
        }
    }
    return false;
}

static void resolve_game_files_win32(const char*& eboot_arg, bool has_cli_eboot, bool headless_launcher)
{
    static char s_eboot_buf[MAX_PATH];
    char cfg_path[MAX_PATH] = "mlb16_config.ini";
    if (!headless_launcher) {
        char exe_dir[MAX_PATH] = {};
        if (GetModuleFileNameA(NULL, exe_dir, sizeof(exe_dir))) {
            char* slash = strrchr(exe_dir, '\\');
            if (slash) {
                *(slash + 1) = '\0';
                snprintf(cfg_path, sizeof(cfg_path), "%smlb16_config.ini", exe_dir);
            }
        }
    }

    char iso_buf[MAX_PATH]   = {};
    char dkey_buf[64]        = {};
    char dump_dir[MAX_PATH]  = {};
    char cfg_eboot[MAX_PATH] = {};
    if (!headless_launcher) {
        if (FILE* f = fopen(cfg_path, "r")) {
            char line[512];
            while (fgets(line, sizeof(line), f)) {
                size_t len = strlen(line);
                while (len && (line[len - 1] == '\n' || line[len - 1] == '\r')) line[--len] = '\0';
                if (strncmp(line, "iso_path=", 9) == 0)
                    snprintf(iso_buf, sizeof(iso_buf), "%s", line + 9);
                else if (strncmp(line, "dkey=", 5) == 0)
                    snprintf(dkey_buf, sizeof(dkey_buf), "%s", line + 5);
                else if (strncmp(line, "dump_dir=", 9) == 0)
                    snprintf(dump_dir, sizeof(dump_dir), "%s", line + 9);
                else if (strncmp(line, "eboot_path=", 11) == 0)
                    snprintf(cfg_eboot, sizeof(cfg_eboot), "%s", line + 11);
            }
            fclose(f);
        }
    }

    bool dirty = false;
    const char* env_vfs = getenv("PS3_VFS_ROOT");
    const char* env_iso = getenv("PS3_ISO_PATH");
    const bool has_iso_env = env_iso && *env_iso && file_exists_win32(env_iso);
    const bool has_vfs_env = env_vfs && *env_vfs && strcmp(env_vfs, "vfs") != 0 && dir_exists_win32(env_vfs);

    if (has_vfs_env) {
        snprintf(dump_dir, sizeof(dump_dir), "%s", env_vfs);
        normalize_dump_root(dump_dir, sizeof(dump_dir));
        _putenv_s("PS3_VFS_ROOT", dump_dir);
    } else if (has_iso_env) {
        snprintf(iso_buf, sizeof(iso_buf), "%s", env_iso);
    } else if (headless_launcher) {
        fprintf(stderr, "ERROR: No valid game ISO or extracted PS3_GAME folder was provided.\n");
        exit(3);
    } else {
        if (file_exists_win32(iso_buf)) {
            _putenv_s("PS3_ISO_PATH", iso_buf);
            if (!getenv("PS3_ISO_DKEY")) {
                if (strlen(dkey_buf) != 32) read_dkey_sidecar(iso_buf, dkey_buf, sizeof(dkey_buf));
                if (strlen(dkey_buf) == 32) _putenv_s("PS3_ISO_DKEY", dkey_buf);
            }
        } else if (dir_exists_win32(dump_dir)) {
            normalize_dump_root(dump_dir, sizeof(dump_dir));
            _putenv_s("PS3_VFS_ROOT", dump_dir);
        } else if (dir_exists_win32("vfs\\PS3_GAME\\USRDIR") && file_exists_win32("vfs\\PS3_GAME\\USRDIR\\EBOOT.ELF")) {
            snprintf(dump_dir, sizeof(dump_dir), "vfs");
        } else {
            int choice = MessageBoxA(
                NULL,
                "Choose your MLB The Show 16 (BCUS01089) game source:\n\n"
                "  YES = Select PS3 ISO image (.iso)\n"
                "  NO  = Select extracted PS3_GAME dump folder",
                "MLB 16 Recomp - Game Setup",
                MB_YESNOCANCEL | MB_ICONQUESTION);
            if (choice == IDYES) {
                printf("[launcher] Select your MLB The Show 16 (BCUS01089) PS3 ISO...\n");
                if (pick_file_dialog("Select MLB The Show 16 (USA) PS3 ISO",
                                     "PS3 ISO Images (*.iso)\0*.iso\0All Files (*.*)\0*.*\0",
                                     iso_buf, sizeof(iso_buf))) {
                    _putenv_s("PS3_ISO_PATH", iso_buf);
                    read_dkey_sidecar(iso_buf, dkey_buf, sizeof(dkey_buf));
                    if (strlen(dkey_buf) == 32) _putenv_s("PS3_ISO_DKEY", dkey_buf);
                    dirty = true;
                }
            } else if (choice == IDNO) {
                printf("[launcher] Select your MLB The Show 16 (BCUS01089) PS3 dump folder (containing PS3_GAME)...\n");
                if (pick_folder_dialog("Select MLB The Show 16 (BCUS01089) Dump Folder (containing PS3_GAME)",
                                       dump_dir, sizeof(dump_dir))) {
                    normalize_dump_root(dump_dir, sizeof(dump_dir));
                    if (dir_exists_win32(dump_dir)) _putenv_s("PS3_VFS_ROOT", dump_dir);
                    dirty = true;
                }
            }
        }
    }

    if (dir_exists_win32(dump_dir)) {
        char sfo_probe[MAX_PATH] = {};
        snprintf(sfo_probe, sizeof(sfo_probe), "%s/PS3_GAME/PARAM.SFO", dump_dir);
        for (char* p = sfo_probe; *p; p++) if (*p == '\\') *p = '/';
        if (file_exists_win32(sfo_probe))
            snprintf(g_dump_sfo_path, sizeof(g_dump_sfo_path), "%s", sfo_probe);
    }

    if (!has_cli_eboot || !file_exists_win32(eboot_arg)) {
        char probe_usrdir[MAX_PATH] = {};
        char probe_root[MAX_PATH]   = {};
        char probe_iso[MAX_PATH]    = {};
        if (dir_exists_win32(dump_dir)) {
            snprintf(probe_usrdir, sizeof(probe_usrdir), "%s\\PS3_GAME\\USRDIR\\EBOOT.ELF", dump_dir);
            snprintf(probe_root,   sizeof(probe_root),   "%s\\EBOOT.ELF", dump_dir);
        }
        if (file_exists_win32(iso_buf)) {
            snprintf(probe_iso, sizeof(probe_iso), "%s", iso_buf);
            char* slash = strrchr(probe_iso, '\\');
            if (!slash) slash = strrchr(probe_iso, '/');
            if (slash) snprintf(slash + 1, sizeof(probe_iso) - (size_t)(slash + 1 - probe_iso), "EBOOT.ELF");
        }
        if (file_exists_win32(probe_usrdir)) {
            snprintf(s_eboot_buf, sizeof(s_eboot_buf), "%s", probe_usrdir);
            eboot_arg = s_eboot_buf;
        } else if (file_exists_win32(probe_root)) {
            snprintf(s_eboot_buf, sizeof(s_eboot_buf), "%s", probe_root);
            eboot_arg = s_eboot_buf;
        } else if (file_exists_win32("EBOOT.elf")) {
            eboot_arg = "EBOOT.elf";
        } else if (file_exists_win32(probe_iso)) {
            snprintf(s_eboot_buf, sizeof(s_eboot_buf), "%s", probe_iso);
            eboot_arg = s_eboot_buf;
        } else if (!headless_launcher && file_exists_win32(cfg_eboot)) {
            snprintf(s_eboot_buf, sizeof(s_eboot_buf), "%s", cfg_eboot);
            eboot_arg = s_eboot_buf;
        } else if (headless_launcher) {
            fprintf(stderr, "ERROR: Decrypted EBOOT.ELF not found. Decrypt EBOOT.BIN and select it in Setup, or place it in PS3_GAME/USRDIR/EBOOT.ELF.\n");
            exit(2);
        } else {
            printf("[launcher] Select decrypted EBOOT.ELF (BCUS01089)...\n");
            if (pick_file_dialog("Select decrypted EBOOT.ELF (BCUS01089)",
                                 "PS3 ELF Executable (*.ELF;*.elf)\0*.ELF;*.elf\0All Files (*.*)\0*.*\0",
                                 cfg_eboot, sizeof(cfg_eboot))) {
                snprintf(s_eboot_buf, sizeof(s_eboot_buf), "%s", cfg_eboot);
                eboot_arg = s_eboot_buf;
                dirty = true;
            }
        }
    }

    if (dirty && !headless_launcher) {
        if (FILE* f = fopen(cfg_path, "w")) {
            if (iso_buf[0])   fprintf(f, "iso_path=%s\n", iso_buf);
            if (dkey_buf[0])  fprintf(f, "dkey=%s\n", dkey_buf);
            if (dump_dir[0])  fprintf(f, "dump_dir=%s\n", dump_dir);
            if (cfg_eboot[0]) fprintf(f, "eboot_path=%s\n", cfg_eboot);
            fclose(f);
        }
    }
}

static void ensure_dir_recursive_win32(const char* dir)
{
    if (!dir || !*dir) return;
    char tmp[1024];
    snprintf(tmp, sizeof(tmp), "%s", dir);
    char* p = tmp;
    if (p[0] && p[1] == ':') p += 2;
    while (*p == '\\' || *p == '/') p++;
    for (; *p; p++) {
        if (*p == '\\' || *p == '/') {
            char saved = *p;
            *p = '\0';
            CreateDirectoryA(tmp, NULL);
            *p = saved;
        }
    }
    CreateDirectoryA(tmp, NULL);
}

static int64_t host_file_size_win32(const char* path)
{
    if (!path || !*path) return -1;
    WIN32_FILE_ATTRIBUTE_DATA fad = {};
    if (!GetFileAttributesExA(path, GetFileExInfoStandard, &fad)) return -1;
    if (fad.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) return -1;
    return (int64_t)(((uint64_t)fad.nFileSizeHigh << 32) | (uint64_t)fad.nFileSizeLow);
}

static bool read_magic4_host(const char* path, uint8_t out[4])
{
    if (!path || !*path) return false;
    FILE* f = fopen(path, "rb");
    if (!f) return false;
    size_t n = fread(out, 1, 4, f);
    fclose(f);
    return n == 4;
}

static bool read_magic4_ps3_game(const char* dump_root, const char* rel, uint8_t out[4])
{
    if (ps3_iso_is_active()) {
        char gpath[1024];
        snprintf(gpath, sizeof(gpath), "/dev_bdvd/PS3_GAME/%s", rel);
        int iso_fd = ps3_iso_open(gpath);
        if (iso_fd <= 0) return false;
        int64_t n = ps3_iso_pread(iso_fd, 0, out, 4);
        ps3_iso_close(iso_fd);
        return n == 4;
    }
    if (dump_root && dump_root[0]) {
        char spath[1024];
        snprintf(spath, sizeof(spath), "%s/PS3_GAME/%s", dump_root, rel);
        return read_magic4_host(spath, out);
    }
    return false;
}

static int64_t src_file_size_ps3_game(const char* dump_root, const char* rel)
{
    if (ps3_iso_is_active()) {
        char gpath[1024];
        snprintf(gpath, sizeof(gpath), "/dev_bdvd/PS3_GAME/%s", rel);
        uint64_t sz = 0;
        int is_dir = 0;
        if (ps3_iso_stat(gpath, &sz, &is_dir) == 0 && !is_dir)
            return (int64_t)sz;
        return -1;
    }
    if (dump_root && dump_root[0]) {
        char spath[1024];
        snprintf(spath, sizeof(spath), "%s/PS3_GAME/%s", dump_root, rel);
        return host_file_size_win32(spath);
    }
    return -1;
}

static bool copy_ps3_game_file(const char* dump_root, const char* rel,
                               const char* dst_path, int64_t expected_size)
{
    const size_t kBufSize = 1024 * 1024;
    void* buf = malloc(kBufSize);
    if (!buf) return false;

    char tmp_path[1024];
    snprintf(tmp_path, sizeof(tmp_path), "%s.tmp", dst_path);

    FILE* out = fopen(tmp_path, "wb");
    if (!out) {
        free(buf);
        return false;
    }

    bool ok = false;
    uint64_t written = 0;
    if (ps3_iso_is_active()) {
        char gpath[1024];
        snprintf(gpath, sizeof(gpath), "/dev_bdvd/PS3_GAME/%s", rel);
        int iso_fd = ps3_iso_open(gpath);
        if (iso_fd > 0) {
            ok = true;
            while (written < (uint64_t)expected_size) {
                uint64_t rem = (uint64_t)expected_size - written;
                uint64_t chunk = (rem < kBufSize) ? rem : kBufSize;
                int64_t n = ps3_iso_pread(iso_fd, written, buf, chunk);
                if (n <= 0 || fwrite(buf, 1, (size_t)n, out) != (size_t)n) {
                    ok = false;
                    break;
                }
                written += (uint64_t)n;
            }
            ps3_iso_close(iso_fd);
        }
    } else if (dump_root && dump_root[0]) {
        char spath[1024];
        snprintf(spath, sizeof(spath), "%s/PS3_GAME/%s", dump_root, rel);
        FILE* in = fopen(spath, "rb");
        if (in) {
            ok = true;
            for (;;) {
                size_t n = fread(buf, 1, kBufSize, in);
                if (n > 0) {
                    if (fwrite(buf, 1, n, out) != n) {
                        ok = false;
                        break;
                    }
                    written += n;
                }
                if (n < kBufSize) {
                    if (ferror(in)) ok = false;
                    break;
                }
            }
            fclose(in);
        }
    }

    if (fflush(out) != 0) ok = false;
    fclose(out);
    free(buf);

    if (ok && written == (uint64_t)expected_size &&
        MoveFileExA(tmp_path, dst_path, MOVEFILE_REPLACE_EXISTING)) {
        return true;
    }
    DeleteFileA(tmp_path);
    return false;
}

static bool tex_mip0_is_0xcd_poisoned(FILE* f, uint64_t tex_base, uint64_t file_size)
{
    if (tex_base + 0x40180ull > file_size) return false;
    if (_fseeki64(f, (int64_t)tex_base, SEEK_SET) != 0) return false;
    uint8_t magic[8] = {};
    if (fread(magic, 1, sizeof(magic), f) != sizeof(magic)) return false;
    if (memcmp(magic, "0FFI00XT", 8) != 0) return false;

    static const uint8_t kPoisonBlock[8] = { 0x79, 0xCE, 0x79, 0xCE, 0x00, 0x00, 0x00, 0x00 };
    static const uint64_t kOffsets[2] = { 0x180ull, 0x20180ull };
    uint8_t buf[4096];
    for (uint64_t rel : kOffsets) {
        if (_fseeki64(f, (int64_t)(tex_base + rel), SEEK_SET) != 0) return false;
        if (fread(buf, 1, sizeof(buf), f) != sizeof(buf)) return false;
        for (size_t off = 0; off < sizeof(buf); off += sizeof(kPoisonBlock)) {
            if (memcmp(buf + off, kPoisonBlock, sizeof(kPoisonBlock)) != 0)
                return false;
        }
    }
    return true;
}

/* Pre-0.6.0 builds did not read back dynamically allocated MAIN-RAM bake
 * targets, so SPU DXT1 compression persisted 0xCDCDCDCD as solid off-white
 * (79ce79ce00000000) in HeadFaceCacheFile. Detect and remove stale caches so
 * the game re-bakes clean faces on the next match. */
static void invalidate_stale_head_face_cache(const char* gd_usrdir)
{
    char cache_path[1024];
    snprintf(cache_path, sizeof(cache_path), "%s/HeadFaceCacheFile", gd_usrdir);

    FILE* f = fopen(cache_path, "rb");
    if (!f) return;

    if (_fseeki64(f, 0, SEEK_END) != 0) {
        fclose(f);
        return;
    }
    const int64_t fsz = _ftelli64(f);
    if (fsz < 0x30 || _fseeki64(f, 0, SEEK_SET) != 0) {
        fclose(f);
        return;
    }
    const uint64_t file_size = (uint64_t)fsz;

    uint8_t hdr[0x30] = {};
    if (fread(hdr, 1, sizeof(hdr), f) != sizeof(hdr)) {
        fclose(f);
        return;
    }

    auto be16 = [](const uint8_t* p) -> uint16_t {
        return (uint16_t)(((uint16_t)p[0] << 8) | p[1]);
    };
    auto be32 = [](const uint8_t* p) -> uint32_t {
        return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) |
               ((uint32_t)p[2] << 8)  |  (uint32_t)p[3];
    };

    const uint32_t hdr_size  = be32(hdr + 0x00);
    const uint32_t cap       = be16(hdr + 0x06);
    const uint32_t sz_model  = be32(hdr + 0x18);
    const uint32_t sz_color  = be32(hdr + 0x1C);
    const uint32_t sz_norm   = be32(hdr + 0x20);
    const uint32_t cnt_color = be32(hdr + 0x28);
    const uint32_t cnt_norm  = be32(hdr + 0x2C);

    const uint64_t slot_stride = (uint64_t)sz_model + (uint64_t)sz_color + (uint64_t)sz_norm;
    if (hdr_size < 0x30u || hdr_size > 0x10000u ||
        cap == 0u || cap > 4096u ||
        sz_color < 0x40180u || sz_norm < 0x40180u ||
        slot_stride == 0ull) {
        fclose(f);
        return;
    }

    bool poisoned = false;
    const char* bad_kind = nullptr;
    uint32_t bad_slot = 0;

    const uint32_t color_limit = (cnt_color < cap) ? cnt_color : cap;
    for (uint32_t i = 0; i < color_limit; i++) {
        const uint64_t tex_base = (uint64_t)hdr_size + (uint64_t)i * slot_stride + sz_model;
        if (tex_mip0_is_0xcd_poisoned(f, tex_base, file_size)) {
            poisoned = true;
            bad_kind = "color";
            bad_slot = i;
            break;
        }
    }

    if (!poisoned) {
        const uint32_t norm_limit = (cnt_norm < cap) ? cnt_norm : cap;
        for (uint32_t i = 0; i < norm_limit; i++) {
            const uint64_t tex_base = (uint64_t)hdr_size + (uint64_t)i * slot_stride + sz_model + sz_color;
            if (tex_mip0_is_0xcd_poisoned(f, tex_base, file_size)) {
                poisoned = true;
                bad_kind = "normal";
                bad_slot = i;
                break;
            }
        }
    }

    fclose(f);

    if (poisoned) {
        if (DeleteFileA(cache_path)) {
            printf("[boot] invalidated stale HeadFaceCacheFile (pre-0.6.0 %s texture in slot %u)\n",
                   bad_kind, bad_slot);
        } else if (GetLastError() != ERROR_FILE_NOT_FOUND) {
            fprintf(stderr, "[boot] WARNING: could not invalidate stale HeadFaceCacheFile\n");
        }
    }
}

/* Pre-seed MLB 16 Game Data metadata + SPECIALWAD (~10 MB) so Run 1 skips the
 * multi-minute unrendered 5/10 GB copy (leaving /dev_bdvd fallback for WADs),
 * clean up any truncated WADs from previously aborted installs, and ensure ISO
 * mode resolves PARAM.SFO instead of falling back to BLES00000. */
static void prepare_mlb16_gamedata_and_sfo(void)
{
    const bool iso_active = (ps3_iso_is_active() != 0);
    const char* dump_root = nullptr;
    if (!iso_active) {
        const char* candidates[] = { getenv("PS3_VFS_ROOT"), ppu_vfs_root };
        for (const char* cand : candidates) {
            if (!cand || !*cand) continue;
            char probe[1024];
            snprintf(probe, sizeof(probe), "%s/PS3_GAME/PARAM.SFO", cand);
            if (file_exists_win32(probe)) {
                dump_root = cand;
                break;
            }
        }
        if (!dump_root) return;
    }

    const char* hdd0_root = getenv("PS3_HDD0_ROOT");
    if (!hdd0_root || !*hdd0_root) hdd0_root = "vfs\\dev_hdd0";

    char gd_dir[1024], gd_usrdir[1024];
    snprintf(gd_dir, sizeof(gd_dir), "%s/game/BCUS01089_R", hdd0_root);
    snprintf(gd_usrdir, sizeof(gd_usrdir), "%s/USRDIR", gd_dir);
    ensure_dir_recursive_win32(gd_usrdir);
    invalidate_stale_head_face_cache(gd_usrdir);

    static const char* const kOptionalWads[] = {
        "USRDIR/MLBPS3_GD.WAD",
        "USRDIR/MLBPS3_EXT.WAD",
    };
    for (const char* wad_rel : kOptionalWads) {
        char wad_path[1024], hdr_path[1024], hdr_rel[128];
        snprintf(hdr_rel, sizeof(hdr_rel), "%s.HDR", wad_rel);
        snprintf(wad_path, sizeof(wad_path), "%s/%s", gd_dir, wad_rel);
        snprintf(hdr_path, sizeof(hdr_path), "%s/%s", gd_dir, hdr_rel);

        int64_t wad_disk = host_file_size_win32(wad_path);
        int64_t hdr_disk = host_file_size_win32(hdr_path);
        if (wad_disk < 0 && hdr_disk < 0) continue;

        int64_t wad_src = src_file_size_ps3_game(dump_root, wad_rel);
        int64_t hdr_src = src_file_size_ps3_game(dump_root, hdr_rel);
        bool bad_wad = (wad_disk >= 0 && wad_src > 0 && wad_disk != wad_src);
        bool bad_hdr = (hdr_disk >= 0 && hdr_src > 0 && hdr_disk != hdr_src);
        bool orphan  = (wad_disk < 0 && hdr_disk >= 0) ||
                       (wad_disk >= 0 && hdr_disk < 0 && hdr_src > 0);
        if (bad_wad || bad_hdr || orphan) {
            printf("[boot] cleaning incomplete Game Data install (%s: disk=%lld src=%lld)\n",
                   wad_rel, (long long)wad_disk, (long long)wad_src);
            if (wad_disk >= 0) DeleteFileA(wad_path);
            if (hdr_disk >= 0) DeleteFileA(hdr_path);
        }
    }

    static const struct {
        const char* rel;
        bool exact_size;
    } kSeedFiles[] = {
        { "PARAM.SFO",                 false },
        { "ICON0.PNG",                 false },
        { "ICON1.PAM",                 false },
        { "PIC1.PNG",                  false },
        { "SND0.AT3",                  false },
        { "USRDIR/SPECIALWAD.SDAT",    true  },
        { "USRDIR/SPECIALWADHDR.SDAT", true  },
    };
    for (const auto& item : kSeedFiles) {
        int64_t src_sz = src_file_size_ps3_game(dump_root, item.rel);
        if (src_sz <= 0) continue;

        char dst_path[1024];
        snprintf(dst_path, sizeof(dst_path), "%s/%s", gd_dir, item.rel);
        int64_t disk_sz = host_file_size_win32(dst_path);
        bool need_copy = item.exact_size ? (disk_sz != src_sz) : (disk_sz <= 0);
        if (!need_copy && item.exact_size) {
            uint8_t dst_magic[4] = {}, src_magic[4] = {};
            if (read_magic4_host(dst_path, dst_magic) &&
                read_magic4_ps3_game(dump_root, item.rel, src_magic) &&
                memcmp(dst_magic, src_magic, 4) != 0) {
                printf("[boot] replacing corrupted Game Data '%s'\n", item.rel);
                need_copy = true;
            }
        }
        if (item.exact_size) {
            char cache_path[sizeof(dst_path) + sizeof(".dec")];
            snprintf(cache_path, sizeof(cache_path), "%s.dec", dst_path);
            const int64_t cache_sz = host_file_size_win32(cache_path);
            // Older builds could write the disc file into this generated cache during install.
            if (cache_sz >= 0 && (need_copy || cache_sz == 0 || cache_sz == src_sz)) {
                if (DeleteFileA(cache_path))
                    printf("[boot] invalidated stale Game Data cache '%s.dec'\n", item.rel);
                else if (GetLastError() != ERROR_FILE_NOT_FOUND)
                    fprintf(stderr, "[boot] WARNING: could not invalidate Game Data cache '%s.dec'\n", item.rel);
            }
        }
        if (!need_copy) continue;

        if (copy_ps3_game_file(dump_root, item.rel, dst_path, src_sz)) {
            printf("[boot] staged Game Data '%s' (%lld bytes)\n",
                   item.rel, (long long)src_sz);
        } else {
            fprintf(stderr, "[boot] WARNING: failed to stage Game Data '%s'\n", item.rel);
        }
    }

    if (!file_exists_win32(g_dump_sfo_path)) {
        char seeded_sfo[1024];
        snprintf(seeded_sfo, sizeof(seeded_sfo), "%s/PARAM.SFO", gd_dir);
        for (char* p = seeded_sfo; *p; p++) if (*p == '\\') *p = '/';
        if (file_exists_win32(seeded_sfo))
            snprintf(g_dump_sfo_path, sizeof(g_dump_sfo_path), "%s", seeded_sfo);
    }
}
#endif

#ifdef _WIN32
static const char* parse_cli_flag_val(int argc, char** argv, int& idx, const char* name)
{
    size_t nlen = strlen(name);
    const char* a = argv[idx];
    if (strncmp(a, name, nlen) != 0) return nullptr;
    if (a[nlen] == '=') return a + nlen + 1;
    if (a[nlen] == '\0' && idx + 1 < argc) return argv[++idx];
    return nullptr;
}
#endif

int main(int argc, char** argv)
{
    const char* eboot_arg = "EBOOT.elf";
    bool has_cli_eboot = false;
    bool cli_game_set = false;
    bool headless_launcher = false;

#ifdef _WIN32
#pragma comment(lib, "winmm.lib")
    const char* cli_game_path = nullptr;
    const char* cli_data_path = nullptr;
    bool explicit_fs = false;

    for (int i = 1; i < argc; i++) {
        const char* v = nullptr;
        if ((v = parse_cli_flag_val(argc, argv, i, "--game")) != nullptr) {
            cli_game_path = v;
            cli_game_set = true;
        } else if ((v = parse_cli_flag_val(argc, argv, i, "--eboot")) != nullptr) {
            eboot_arg = v;
            has_cli_eboot = true;
        } else if ((v = parse_cli_flag_val(argc, argv, i, "--data")) != nullptr) {
            cli_data_path = v;
        } else if (strcmp(argv[i], "--fullscreen") == 0) {
            _putenv_s("PS3_FULLSCREEN", "1");
            explicit_fs = true;
        } else if (strcmp(argv[i], "--windowed") == 0) {
            _putenv_s("PS3_FULLSCREEN", "0");
            explicit_fs = true;
        } else if ((v = parse_cli_flag_val(argc, argv, i, "--resolution")) != nullptr) {
            char rw[16], rh[16];
            if (parse_resolution_arg_win32(v, rw, sizeof(rw), rh, sizeof(rh))) {
                _putenv_s("PS3RECOMP_RENDER_WIDTH", rw);
                _putenv_s("PS3_WINDOW_WIDTH", rw);
                _putenv_s("PS3_WINDOW_HEIGHT", rh);
            }
        } else if ((v = parse_cli_flag_val(argc, argv, i, "--vsync")) != nullptr) {
            if (_stricmp(v, "off") == 0 || strcmp(v, "0") == 0)
                _putenv_s("D3D12_VSYNC", "0");
            else if (_stricmp(v, "on") == 0 || strcmp(v, "1") == 0)
                _putenv_s("D3D12_VSYNC", "1");
        } else if (strcmp(argv[i], "--unlock-fps") == 0) {
            _putenv_s("D3D12_VSYNC", "0");
            _putenv_s("PS3RECOMP_GCM_FLIP_PACING", "unlimited");
        } else if ((v = parse_cli_flag_val(argc, argv, i, "--flip-pacing")) != nullptr) {
            _putenv_s("PS3RECOMP_GCM_FLIP_PACING", v);
        } else if ((v = parse_cli_flag_val(argc, argv, i, "--aniso")) != nullptr) {
            int an = atoi(v);
            if (an >= 0 && an <= 16) {
                char ab[8];
                snprintf(ab, sizeof(ab), "%d", an);
                _putenv_s("PS3RECOMP_ANISO", ab);
            }
        } else if ((v = parse_cli_flag_val(argc, argv, i, "--msaa")) != nullptr) {
            if (_stricmp(v, "off") == 0 || strcmp(v, "0") == 0 || strcmp(v, "1") == 0)
                _putenv_s("PS3RECOMP_MSAA", "0");
            else if (strcmp(v, "2") == 0 || _stricmp(v, "2x") == 0)
                _putenv_s("PS3RECOMP_MSAA", "2");
            else if (strcmp(v, "4") == 0 || _stricmp(v, "4x") == 0)
                _putenv_s("PS3RECOMP_MSAA", "4");
        } else if ((v = parse_cli_flag_val(argc, argv, i, "--aa")) != nullptr) {
            if (_stricmp(v, "off") == 0 || strcmp(v, "0") == 0)
                _putenv_s("PS3_AA", "off");
            else if (_stricmp(v, "smaa") == 0)
                _putenv_s("PS3_AA", "smaa");
        } else if ((v = parse_cli_flag_val(argc, argv, i, "--edge-hle")) != nullptr) {
            if (_stricmp(v, "off") == 0 || strcmp(v, "0") == 0)
                _putenv_s("EDGE_HLE", "0");
            else if (_stricmp(v, "on") == 0 || strcmp(v, "1") == 0)
                _putenv_s("EDGE_HLE", "1");
        } else if (strcmp(argv[i], "--online") == 0) {
            _putenv_s("MLB16_LOCAL_SERVER", "1");
            _putenv_s("PS3_NET_ONLINE", "1");
        } else if (strcmp(argv[i], "--offline") == 0) {
            _putenv_s("MLB16_LOCAL_SERVER", "");
            _putenv_s("PS3_NET_ONLINE", "");
        } else if ((v = parse_cli_flag_val(argc, argv, i, "--server-host")) != nullptr) {
            _putenv_s("MLB16_SERVER_HOST", v);
        } else if ((v = parse_cli_flag_val(argc, argv, i, "--server-port")) != nullptr) {
            _putenv_s("MLB16_SERVER_PORT", v);
        } else if ((v = parse_cli_flag_val(argc, argv, i, "--online-id")) != nullptr) {
            _putenv_s("PS3_NP_ONLINE_ID", v);
        } else if (argv[i][0] != '-' && !has_cli_eboot) {
            eboot_arg = argv[i];
            has_cli_eboot = true;
        }
    }

    {
        const char* rl = getenv("RECOMPLAUNCHER");
        headless_launcher = (rl && *rl && strcmp(rl, "0") != 0) || cli_game_set;
    }

    if (!explicit_fs && !getenv("PS3_FULLSCREEN")) {
        const char* rl_mode = getenv("RECOMPLAUNCHER_MODE");
        if (rl_mode && _stricmp(rl_mode, "bigpicture") == 0)
            _putenv_s("PS3_FULLSCREEN", "1");
    }

    const char* resolved_data_dir = (cli_data_path && *cli_data_path) ? cli_data_path : getenv("RECOMPLAUNCHER_DATA");
    if (resolved_data_dir && *resolved_data_dir) {
        char gd[1024], tr[1024], h0[1024], h1[1024];
        snprintf(gd, sizeof(gd), "%s\\gamedata", resolved_data_dir);
        snprintf(tr, sizeof(tr), "%s\\gamedata\\trophies", resolved_data_dir);
        snprintf(h0, sizeof(h0), "%s\\dev_hdd0", resolved_data_dir);
        snprintf(h1, sizeof(h1), "%s\\dev_hdd1", resolved_data_dir);
        ensure_dir_recursive_win32(gd);
        ensure_dir_recursive_win32(tr);
        ensure_dir_recursive_win32(h0);
        ensure_dir_recursive_win32(h1);
        if (!getenv("PS3_GAMEDATA_ROOT")) _putenv_s("PS3_GAMEDATA_ROOT", gd);
        if (!getenv("PS3_HDD0_ROOT"))     _putenv_s("PS3_HDD0_ROOT", h0);
        if (!getenv("PS3_HDD1_ROOT"))     _putenv_s("PS3_HDD1_ROOT", h1);
    }

    {
        const char* headless = getenv("PS3_SAVEDATA_HEADLESS");
        if (!headless || strcmp(headless, "1") != 0)
            cellSaveData_set_picker_callback(mlb16_savedata_picker_win32);
    }

    if (cli_game_set) {
        if (cli_game_path && dir_exists_win32(cli_game_path)) {
            char root_buf[MAX_PATH] = {};
            snprintf(root_buf, sizeof(root_buf), "%s", cli_game_path);
            normalize_dump_root(root_buf, sizeof(root_buf));
            _putenv_s("PS3_VFS_ROOT", root_buf);
            _putenv_s("PS3_ISO_PATH", "");
        } else if (cli_game_path && file_exists_win32(cli_game_path)) {
            _putenv_s("PS3_ISO_PATH", cli_game_path);
            if (!getenv("PS3_ISO_DKEY")) {
                char dkey[64] = {};
                read_dkey_sidecar(cli_game_path, dkey, sizeof(dkey));
                if (strlen(dkey) == 32) _putenv_s("PS3_ISO_DKEY", dkey);
            }
        } else {
            fprintf(stderr, "ERROR: Game path does not exist: %s\n", cli_game_path ? cli_game_path : "(null)");
            return 3;
        }
    }
#else
    if (argc >= 2) {
        eboot_arg = argv[1];
        has_cli_eboot = true;
    }
#endif

#ifdef _WIN32
#pragma comment(lib, "winmm.lib")
    /* Make physical pixel resolutions (720p/1080p/1440p/4K) exact under Windows DPI scaling. */
    {
        HMODULE u32 = GetModuleHandleA("user32.dll");
        typedef BOOL(WINAPI* SetDpiCtxFn)(HANDLE);
        SetDpiCtxFn set_ctx = u32 ? (SetDpiCtxFn)GetProcAddress(u32, "SetProcessDpiAwarenessContext") : NULL;
        if (!set_ctx || !set_ctx((HANDLE)(LONG_PTR)-4 /* PER_MONITOR_AWARE_V2 */))
            SetProcessDPIAware();
    }
    /* 1 ms timer resolution. The default granularity is about 15.6 ms, which
     * inflates every shorter wait the title makes and throttles the whole
     * thing. POSIX timers are already fine-grained. */
    timeBeginPeriod(1);
    setvbuf(stdout, NULL, _IONBF, 0);   /* unbuffered: do not lose prints on a kill */
    if (!getenv("PS3_VFS_ROOT")) _putenv_s("PS3_VFS_ROOT", "vfs");
    if (!getenv("PS3_HDD0_ROOT")) _putenv_s("PS3_HDD0_ROOT", "vfs\\dev_hdd0");
    if (!getenv("PS3_HDD1_ROOT")) _putenv_s("PS3_HDD1_ROOT", "vfs\\dev_hdd1");
    if (!getenv("GCM_FLIPCB_ONTICK")) _putenv_s("GCM_FLIPCB_ONTICK", "1");
    if (!getenv("GCM_HANDLER_THREAD")) _putenv_s("GCM_HANDLER_THREAD", "1");
    if (!getenv("GCM_PARK_GRACE_MS")) _putenv_s("GCM_PARK_GRACE_MS", "15000");
    if (!getenv("PS3RECOMP_GCM_FLIP_PACING")) {
        const char* vsync_env = getenv("D3D12_VSYNC");
        if (vsync_env && strcmp(vsync_env, "0") == 0)
            _putenv_s("PS3RECOMP_GCM_FLIP_PACING", "unlimited");
        else
            _putenv_s("PS3RECOMP_GCM_FLIP_PACING", "adaptive");
    }
    if (!getenv("PS3RECOMP_SPURS_WORKER_WAKE")) _putenv_s("PS3RECOMP_SPURS_WORKER_WAKE", "1");
    if (!getenv("PS3RECOMP_GCM_PPU_PUT_KICK")) _putenv_s("PS3RECOMP_GCM_PPU_PUT_KICK", "1");
    if (!getenv("PS3RECOMP_GCM_SPU_PUT_KICK")) _putenv_s("PS3RECOMP_GCM_SPU_PUT_KICK", "1");
    if (!getenv("PS3_AUDIO_BUF_MS")) _putenv_s("PS3_AUDIO_BUF_MS", "150");
    if (!getenv("GCM_PREPARE_FLIP_ONLY")) _putenv_s("GCM_PREPARE_FLIP_ONLY", "1");
    if (!getenv("SPURS_IDLE_PROBE")) _putenv_s("SPURS_IDLE_PROBE", "0");
    if (!getenv("PS3RECOMP_SPURS_STORE_WAKE")) _putenv_s("PS3RECOMP_SPURS_STORE_WAKE", "1");
    if (!getenv("PS3RECOMP_SPU_LOCKED_LLAR")) _putenv_s("PS3RECOMP_SPU_LOCKED_LLAR", "1");
    if (!getenv("PS3RECOMP_SPU_LIVE_HOLDERS")) _putenv_s("PS3RECOMP_SPU_LIVE_HOLDERS", "1");
    if (!getenv("SPU_MFC_LOOKUP_CACHE")) _putenv_s("SPU_MFC_LOOKUP_CACHE", "1");
    if (!getenv("PS3RECOMP_PPU_RESV_OPEN_COUNT")) _putenv_s("PS3RECOMP_PPU_RESV_OPEN_COUNT", "1");
    if (!getenv("PS3RECOMP_MSAA")) _putenv_s("PS3RECOMP_MSAA", "4");
    if (!getenv("PS3_AA"))         _putenv_s("PS3_AA", "smaa");
#endif

    printf("=== MLB The Show 16 (ps3recomp) ===\n");
#ifdef _WIN32
    resolve_game_files_win32(eboot_arg, has_cli_eboot, headless_launcher);
#endif
    {
        const char* iso_env = getenv("PS3_ISO_PATH");
        if (iso_env && *iso_env && ps3_iso_init(NULL, NULL) != 0) {
            fprintf(stderr, "ERROR: Failed to open PS3 ISO: %s\n", iso_env);
#ifdef _WIN32
            if (!headless_launcher) {
                MessageBoxA(NULL,
                    "The selected PS3 ISO could not be mounted.\n\n"
                    "For an encrypted ISO, place its .dkey beside the ISO "
                    "with the same base name.",
                    "MLB 16 Recomp - ISO error", MB_OK | MB_ICONERROR);
            }
#endif
            return 3;
        }
    }
#ifdef _WIN32
    // The WWS video board compressor reads these render targets from main memory.
    constexpr uint32_t board_scratch_start = 0x00015100u;
    constexpr uint32_t board_scratch_end = 0x002C0100u;
    rsx_d3d12_backend_set_main_rt_readback_range(board_scratch_start,
                                                board_scratch_end - board_scratch_start);
    // The stadium lighting cubemap's SPU compressor starts on an RSX texture label.
    constexpr uint32_t lighting_scratch_start = 0x01775200u;
    constexpr uint32_t lighting_scratch_end = 0x018CA900u;
    rsx_d3d12_backend_set_main_rt_sync_range(lighting_scratch_start,
                                            lighting_scratch_end - lighting_scratch_start);
    // Dynamically allocated MAIN-RAM bake targets (e.g. DD UniCreatorWork / LogoUITexWork)
    // are also compressed on SPU after RSX finish.
    rsx_d3d12_backend_set_main_rt_sync_all(1);
#endif
    g_rsx_ready_evt = CreateEventA(NULL, TRUE, FALSE, NULL);
    CreateThread(NULL, 4u * 1024 * 1024, frame_clock, NULL, 0, NULL);
    if (WaitForSingleObject(g_rsx_ready_evt, 5000) == WAIT_TIMEOUT) {
        fprintf(stderr, "[rsx] WARNING: rsx_backend_init timed out after 5s!\n");
        fflush(stderr);
    }
    /* Build extensions (port_extension.h): null unless one is registered. */
    if (auto prepare = port_extension()->prepare) prepare(eboot_arg);

    if (!alloc_guest_vm()) {
        fprintf(stderr, "ERROR: could not allocate the guest address space\n");
        return 1;
    }

    uint32_t entry = ppu_load_elf(eboot_arg);
    if (!entry) {
        fprintf(stderr, "ERROR: could not load %s\n", eboot_arg);
        return headless_launcher ? 2 : 1;
    }
    disable_mlb16_depth_of_field();
    unlock_mlb16_frame_limiter();

    derive_vfs_root(eboot_arg);
    printf("[boot] VFS root: %s\n", ppu_vfs_root);
#ifdef _WIN32
    prepare_mlb16_gamedata_and_sfo();
    cellGame_init_from_paramsfo(g_dump_sfo_path);
#else
    cellGame_init_from_paramsfo("vfs/PS3_GAME/PARAM.SFO");
#endif

    ppu_recomp_register();   /* lifted function table -> address map */
    ps3_load_prx_modules();  /* this game's lifted system PRX, if it has any */
#ifdef _WIN32
    mlb16_online_ensure_local_server(resolved_data_dir);
#endif
    mlb16_online_register_hle(); /* opt-in online overrides MUST precede ppu_hle_init (first-match NID table) */
    ppu_hle_init();          /* firmware import NID -> HLE handlers */
    g_gcm_resync_diag_hook = cellSpurs_diag_dump;
    ppu_sysprx_register();   /* boot-critical CRT */
    ppu_fs_register();       /* cellFs over the game directory */
    mlb_register_stubs();    /* MLB 16 NID bridges & stubs */
    lv2_init_syscalls();     /* the lv2 syscall table */

    cellPadHostInit();

    /* Install the guest-callback hook, then start the frame clock. It no-ops
     * until the title registers its vblank and flip handlers during init. */
    g_ps3_guest_caller = harness_guest_caller;
    if (auto start = port_extension()->start) start(eboot_arg);
    /* stop runs once at process exit, whichever path ends the run. */
    if (port_extension()->stop) std::atexit(port_extension_stop_once);

    printf("\n[boot] dispatching entry OPD 0x%08X (stack top 0x%08X)\n\n",
           entry, STACK_TOP);

    /* A title that reads its own stack bounds (to find data its parent left
     * below the top, say) gets the stack it really runs on. */
    g_ppu_main_stack_addr = STACK_TOP - STACK_SIZE;
    g_ppu_main_stack_size = STACK_SIZE;

    ps3_sampler_start();
    int rc = run_guest(entry, STACK_TOP);
    printf("\n[boot] ppu_run returned %d (entry function unwound)\n", rc);

    /* A title that called sys_process_exit never reaches this line: that path
     * ends in the host exit(). Getting here means the entry function returned
     * instead, so hand back the status the guest published if it published
     * one. Returning a hardcoded 0 would report success for a run that never
     * got anywhere. */
    return g_sys_process_exit_called ? (int)g_sys_process_exit_code : 0;
}
