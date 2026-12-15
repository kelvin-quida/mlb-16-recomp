/*
 * MLB The Show 16 (BCUS01089) -- game-specific HLE NID bridges & stubs.
 */

#include <cstdio>
#include <cstdint>
#include <cstring>

#include "ps3emu/ps3types.h"
#include "ps3emu/error_codes.h"

extern "C" {
void ps3_hle_register(unsigned int nid, const char* name, void* handler);

/* From ps3recomp/libs/input/cellKb.c */
s32 cellKbGetData(u32 port_no, void* data);

/* From ps3recomp/libs/network/sysNet.c */
int32_t sys_net_bnet_listen(int32_t s, int32_t backlog);
int32_t sys_net_bnet_accept(int32_t s, void* addr, uint32_t* addrlen);
int32_t sys_net_bnet_connect(int32_t s, const void* addr, uint32_t addrlen);
int32_t sys_net_bnet_send(int32_t s, const void* buf, uint32_t len, int32_t flags);
}

extern "C" void ps3_load_prx_modules(void)
{
}

static s32 stub_ok(void) { return 0; }
static s32 stub_enotsup(void) { return (s32)0x80010003u; } /* CELL_ENOSYS */
static s32 stub_gem_not_conn(void) { return (s32)0x80121802u; } /* CELL_GEM_ERROR_NOT_CONNECTED */
static s32 stub_cam_not_open(void) { return (s32)0x80140805u; } /* CELL_CAMERA_ERROR_NOT_OPEN */
static s32 stub_mic_not_open(void) { return (s32)0x80140105u; }
static s32 stub_net_abort(int32_t s, int32_t flags) { (void)s; (void)flags; return 0; }

static s32 mlb_cellKbRead(u32 port_no, void* data)
{
    return cellKbGetData(port_no, data);
}

extern "C" void mlb_register_stubs(void)
{
    /* Core / Graphics / System bridges */
    ps3_hle_register(0x3A33C1FDu, "_cellGcmFunc15", (void*)stub_ok);
    ps3_hle_register(0x42B23552u, "sys_prx_register_library", (void*)stub_ok);
    ps3_hle_register(0xFF0A21B7u, "cellKbRead", (void*)mlb_cellKbRead);
    ps3_hle_register(0xB53C54FAu, "cellOskDialogSetKeyLayoutOption", (void*)stub_ok);
    ps3_hle_register(0xFAA275A4u, "cellSysutilAvconfExt_FAA275A4", (void*)stub_ok);
    ps3_hle_register(0xB20F87B3u, "sys_crashdump_B20F87B3", (void*)stub_ok);
    ps3_hle_register(0x1324948Au, "cellRtc_1324948A", (void*)stub_ok);
    ps3_hle_register(0xCF11C3D6u, "cellRtc_CF11C3D6", (void*)stub_ok);
    ps3_hle_register(0x8B5551A4u, "cellAdec_8B5551A4", (void*)stub_ok);
    ps3_hle_register(0x83FAA354u, "cellHttpUtil_83FAA354", (void*)stub_ok);

    /* BSD sys_net aliases -> sysNet.c */
    ps3_hle_register(0x28E208BBu, "listen",  (void*)sys_net_bnet_listen);
    ps3_hle_register(0xC94F6939u, "accept",  (void*)sys_net_bnet_accept);
    ps3_hle_register(0x64F66D35u, "connect", (void*)sys_net_bnet_connect);
    ps3_hle_register(0xDC751B40u, "send",    (void*)sys_net_bnet_send);
    ps3_hle_register(0x8D1B77FBu, "sys_net_abort_socket", (void*)stub_net_abort);

    /* Optional hardware: Camera / PS Move (libgem) / Mic */
    ps3_hle_register(0x0E63C444u, "cellCameraGetBufferInfoEx", (void*)stub_cam_not_open);

    static const u32 gem_nids[] = {
        0x18EA899Au, 0x1B30CC22u, 0x49609306u, 0x9B9714A4u,
        0xA03EF587u, 0xCE6D7791u, 0xD37B127Au, 0xE3E4F0D6u
    };
    for (u32 n : gem_nids) ps3_hle_register(n, "libgem_stub", (void*)stub_gem_not_conn);

    static const u32 mic_nids[] = {
        0x05709BBFu, 0x65336418u, 0x7903400Eu, 0x87A08D29u, 0xB2C16321u, 0xC414FAA5u
    };
    for (u32 n : mic_nids) ps3_hle_register(n, "cellMic_stub", (void*)stub_mic_not_open);

    static const u32 voice_nids[] = {
        0x2A01013Eu, 0x35D84910u, 0x7BF17B15u, 0x87C71B06u, 0x9D0F4AF1u, 0xDD000886u
    };
    for (u32 n : voice_nids) ps3_hle_register(n, "cellVoice_stub", (void*)stub_ok);

    static const u32 search_nids[] = {
        0x0591826Fu, 0x0A4C8295u, 0x3B210319u, 0x64FB0B76u, 0x774033D6u,
        0x8FE376A6u, 0xBFAB7616u, 0xC81CCF8Au, 0xE73CB0D2u, 0xFFB28491u
    };
    for (u32 n : search_nids) ps3_hle_register(n, "cellSearchUtility_stub", (void*)stub_enotsup);

    static const u32 rec_nids[] = {
        0x39651E01u, 0x4AC76585u, 0x5B45439Du, 0x964CD1B8u, 0xDBF22BD1u
    };
    for (u32 n : rec_nids) ps3_hle_register(n, "cellRec_stub", (void*)stub_enotsup);

    static const u32 vexp_nids[] = { 0x2F457571u, 0x81296524u, 0xC15BE817u };
    for (u32 n : vexp_nids) ps3_hle_register(n, "cellVideoExportUtility_stub", (void*)stub_enotsup);

    static const u32 np_nids[] = {
        0x01FBBC9Bu, 0x168A3117u, 0x1FDB3EC2u, 0x260CAEDDu, 0x27C69EBAu, 0x5E849303u,
        0x6453B27Bu, 0x64A704CCu, 0x95C7BBA3u, 0xBAB91FC9u, 0xD12E40AEu, 0xF2B3338Au
    };
    for (u32 n : np_nids) ps3_hle_register(n, "sceNp_stub", (void*)stub_enotsup);

    static const u32 npc2_nids[] = {
        0x7370D8D0u, 0x972AB46Cu, 0x9825A0FCu, 0xB23E3BD1u, 0xD8A473A3u,
        0xDA8E322Du, 0xDB19194Cu, 0xE51A4944u, 0xFC216890u
    };
    for (u32 n : npc2_nids) ps3_hle_register(n, "sceNpCommerce2_stub", (void*)stub_enotsup);

    static const u32 http_nids[] = {
        0x0B9FEA5Fu, 0x1395D8D1u, 0x2033B878u, 0x211D8BA3u, 0x224E1610u, 0x2960E309u,
        0x296A46CFu, 0x2A1F28F6u, 0x40547D8Bu, 0x434419C8u, 0x473CD9F1u, 0x4D40CF98u,
        0x4F5D8D20u, 0x591C21A8u, 0x5980A293u, 0x5D473170u, 0x660D42A9u, 0x6884CDB7u,
        0x6EED4999u, 0x71714CDCu, 0x8AA5FCD3u, 0x8EAF47A3u, 0xADD66B5Cu, 0xAF73A64Eu,
        0xB6FEB84Bu, 0xBF6E3659u, 0xCAC9FC34u, 0xD7471088u, 0xD7D3CD5Du, 0xDC405507u,
        0xEB9C1E5Eu, 0xED993147u, 0xEE05B0C1u, 0xFCE39343u, 0x61B2BADEu, 0x9638F766u
    };
    for (u32 n : http_nids) ps3_hle_register(n, "cellHttp_stub", (void*)stub_enotsup);
}
