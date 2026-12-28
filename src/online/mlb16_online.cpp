/*
 * MLB 16: The Show (BCUS01089) -- local online / Diamond Dynasty HLE bridge.
 *
 * Keeps ps3recomp/ untouched: registered from mlb_register_stubs() after
 * ppu_hle_init(), overriding cellNetCtl / sceNp / cellSsl / cellHttpUtil /
 * cellHttp imports ONLY when MLB16_LOCAL_SERVER=1 (or --online CLI flag).
 *
 * Key fixes over the base toolkit HLE modules:
 *   - Real PS3 CellHttpUri ABI (28 bytes, 5 guest EAs + port + reserved),
 *     with two-pass pool allocation and query kept inside path.
 *   - Real PS3 cellHttpUtilBase64Encoder (out, in, len).
 *   - Proper guest-pointer translation and big-endian vm_write32/vm_write64
 *     for clientId, transId, sent, received, status code, content length,
 *     and CellHttpHeader out-params.
 *   - Redirects HTTP/HTTPS requests to MLB16_SERVER_HOST:MLB16_SERVER_PORT
 *     (plain HTTP/1.1 on loopback) while preserving the original Host header.
 *   - Full client option getters/setters and safe NP/ticket handlers.
 */

#include "mlb16_online.h"

#ifdef _WIN32
#  ifndef WIN32_LEAN_AND_MEAN
#    define WIN32_LEAN_AND_MEAN
#  endif
#  ifndef NOMINMAX
#    define NOMINMAX
#  endif
#  include <winsock2.h>
#  include <ws2tcpip.h>
#  pragma comment(lib, "ws2_32.lib")
using mlb_sock_t = SOCKET;
static constexpr mlb_sock_t MLB_INVALID_SOCK = INVALID_SOCKET;
static inline void mlb_close_sock(mlb_sock_t s) { closesocket(s); }
#else
#  include <arpa/inet.h>
#  include <netdb.h>
#  include <netinet/in.h>
#  include <sys/socket.h>
#  include <sys/time.h>
#  include <unistd.h>
using mlb_sock_t = int;
static constexpr mlb_sock_t MLB_INVALID_SOCK = -1;
static inline void mlb_close_sock(mlb_sock_t s) { close(s); }
#endif

#include <algorithm>
#include <cctype>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <mutex>
#include <string>
#include <vector>

#include "ps3emu/error_codes.h"
#include "ps3emu/ps3types.h"
#include "vm_watch_hooks.h"

extern "C" {
extern uint8_t* vm_base;
void ps3_hle_register(unsigned int nid, const char* name, void* handler);
void cellSysutilQueueEvent(s32 slot, u32 status, u32 param);
s32  cellSysutilQueueGuestCallbackArgs(u32 opd, const u64 args[8]);
}

namespace {

inline u8 vm_read8(u32 ea) {
    return vm_base[ea];
}

inline void vm_write8(u32 ea, u8 val) {
    vm_note_write(ea, 1);
    vm_base[ea] = val;
}

inline u32 vm_read32(u32 ea) {
    u32 raw = 0;
    std::memcpy(&raw, vm_base + ea, 4);
#ifdef _WIN32
    return _byteswap_ulong(raw);
#else
    return __builtin_bswap32(raw);
#endif
}

inline void vm_write16(u32 ea, u16 val) {
#ifdef _WIN32
    u16 be = _byteswap_ushort(val);
#else
    u16 be = __builtin_bswap16(val);
#endif
    vm_note_write(ea, 2);
    std::memcpy(vm_base + ea, &be, 2);
}

inline void vm_write32(u32 ea, u32 val) {
#ifdef _WIN32
    u32 be = _byteswap_ulong(val);
#else
    u32 be = __builtin_bswap32(val);
#endif
    vm_note_write(ea, 4);
    std::memcpy(vm_base + ea, &be, 4);
}

inline void vm_write64(u32 ea, u64 val) {
#ifdef _WIN32
    u64 be = _byteswap_uint64(val);
#else
    u64 be = __builtin_bswap64(val);
#endif
    vm_note_write(ea, 8);
    std::memcpy(vm_base + ea, &be, 8);
}

// ---------------------------------------------------------------------------
// Constants matching PS3 SDK / ps3recomp headers
// ---------------------------------------------------------------------------
constexpr s32 MLB_CELL_OK = 0;

// cellSysutil
constexpr s32 MLB_SYSUTIL_MAX_CALLBACKS = 4;
constexpr u32 MLB_NETSTART_LOADED       = 0x0801u;
constexpr u32 MLB_NETSTART_FINISHED     = 0x0802u;
constexpr u32 MLB_NETSTART_UNLOADED     = 0x0803u;

// cellNetCtl
constexpr s32 MLB_NET_CTL_STATE_IP_OBTAINED = 3;

// sceNp
constexpr s32 MLB_NP_ERR_INVALID_ARG      = static_cast<s32>(0x8002AA03u);
constexpr s32 MLB_NP_ERR_NO_SUCH_ENTRY    = static_cast<s32>(0x8002AA06u);
constexpr s32 MLB_NP_STATUS_ONLINE        = 3;
constexpr u64 MLB_NP_EVENT_GOT_TICKET     = 255;
constexpr u32 MLB_NP_ONLINEID_MAX         = 16;

// cellHttp
constexpr s32 MLB_HTTP_ERR_NOT_INIT       = static_cast<s32>(0x80710101u);
constexpr s32 MLB_HTTP_ERR_NO_MEMORY      = static_cast<s32>(0x80710103u);
constexpr s32 MLB_HTTP_ERR_NOT_FOUND      = static_cast<s32>(0x80710104u);
constexpr s32 MLB_HTTP_ERR_INVALID_PARAM  = static_cast<s32>(0x80710105u);
constexpr s32 MLB_HTTP_ERR_NO_BUFFER      = static_cast<s32>(0x80710106u);
constexpr s32 MLB_HTTP_ERR_CONN_FAILED    = static_cast<s32>(0x80710107u);
constexpr s32 MLB_HTTP_ERR_SEND_FAILED    = static_cast<s32>(0x80710108u);
constexpr s32 MLB_HTTP_ERR_RECV_FAILED    = static_cast<s32>(0x80710109u);
constexpr s32 MLB_HTTP_ERR_ABORTED        = static_cast<s32>(0x8071010Cu);
constexpr s32 MLB_HTTP_ERR_NO_CONTENT_LEN = static_cast<s32>(0x80710017u);

constexpr s32 MLB_HTTP_UTIL_ERR_INVALID_PARAM = static_cast<s32>(0x80710002u);
constexpr s32 MLB_HTTP_UTIL_ERR_NO_BUFFER     = static_cast<s32>(0x80710003u);

constexpr u32 MLB_HTTP_MAX_CLIENTS      = 8;
constexpr u32 MLB_HTTP_MAX_TRANSACTIONS = 32;

// ---------------------------------------------------------------------------
// Guest memory & environment helpers
// ---------------------------------------------------------------------------
inline u32 to_ea(const void* p) {
    return static_cast<u32>(reinterpret_cast<uintptr_t>(p));
}

inline char* guest_char_ptr(u32 ea) {
    return ea ? reinterpret_cast<char*>(vm_base + ea) : nullptr;
}

inline const char* guest_cstr(u32 ea) {
    return ea ? reinterpret_cast<const char*>(vm_base + ea) : nullptr;
}

inline std::string read_guest_string(u32 ea) {
    if (!ea) return {};
    return std::string(guest_cstr(ea));
}

bool env_truthy(const char* name) {
    const char* v = std::getenv(name);
    if (!v || !*v) return false;
    if (std::strcmp(v, "0") == 0) return false;
#ifdef _WIN32
    if (_stricmp(v, "false") == 0 || _stricmp(v, "off") == 0 || _stricmp(v, "no") == 0) return false;
#else
    if (strcasecmp(v, "false") == 0 || strcasecmp(v, "off") == 0 || strcasecmp(v, "no") == 0) return false;
#endif
    return true;
}

bool online_trace() {
    static int cached = -1;
    if (cached < 0) cached = env_truthy("MLB16_ONLINE_TRACE") ? 1 : 0;
    return cached != 0;
}

std::string server_host() {
    const char* h = std::getenv("MLB16_SERVER_HOST");
    return (h && *h) ? std::string(h) : std::string("127.0.0.1");
}

u16 server_port() {
    const char* p = std::getenv("MLB16_SERVER_PORT");
    if (p && *p) {
        int val = std::atoi(p);
        if (val > 0 && val <= 65535) return static_cast<u16>(val);
    }
    return 10218;
}

std::string online_id() {
    const char* id = std::getenv("PS3_NP_ONLINE_ID");
    std::string out = (id && *id) ? std::string(id) : std::string("PS3Player");
    if (out.size() > MLB_NP_ONLINEID_MAX) out.resize(MLB_NP_ONLINEID_MAX);
    return out;
}

bool iequals(const std::string& a, const std::string& b) {
    if (a.size() != b.size()) return false;
    for (size_t i = 0; i < a.size(); ++i) {
        if (std::tolower(static_cast<unsigned char>(a[i])) !=
            std::tolower(static_cast<unsigned char>(b[i]))) {
            return false;
        }
    }
    return true;
}

std::string trim_copy(const std::string& s) {
    size_t start = 0;
    while (start < s.size() && (s[start] == ' ' || s[start] == '\t' || s[start] == '\r' || s[start] == '\n'))
        ++start;
    size_t end = s.size();
    while (end > start && (s[end - 1] == ' ' || s[end - 1] == '\t' || s[end - 1] == '\r' || s[end - 1] == '\n'))
        --end;
    return s.substr(start, end - start);
}

// ---------------------------------------------------------------------------
// Base64 helper (PS3 cellHttpUtilBase64Encoder)
// ---------------------------------------------------------------------------
const char kBase64Table[] =
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

std::string base64_encode(const uint8_t* data, size_t len) {
    std::string out;
    out.reserve(((len + 2) / 3) * 4);
    for (size_t i = 0; i < len; i += 3) {
        uint32_t n = static_cast<uint32_t>(data[i]) << 16;
        if (i + 1 < len) n |= static_cast<uint32_t>(data[i + 1]) << 8;
        if (i + 2 < len) n |= static_cast<uint32_t>(data[i + 2]);
        out.push_back(kBase64Table[(n >> 18) & 0x3F]);
        out.push_back(kBase64Table[(n >> 12) & 0x3F]);
        out.push_back((i + 1 < len) ? kBase64Table[(n >> 6) & 0x3F] : '=');
        out.push_back((i + 2 < len) ? kBase64Table[n & 0x3F] : '=');
    }
    return out;
}

// ---------------------------------------------------------------------------
// cellNetCtl overrides (only active when MLB16_LOCAL_SERVER=1)
// ---------------------------------------------------------------------------
void broadcast_netstart(u32 status) {
    for (s32 slot = 0; slot < MLB_SYSUTIL_MAX_CALLBACKS; ++slot) {
        cellSysutilQueueEvent(slot, status, 0u);
    }
}

s32 mlb_cellNetCtlGetState(void* state_ptr) {
    u32 state_ea = to_ea(state_ptr);
    if (!state_ea) return static_cast<s32>(0x80130107u); // CELL_NET_CTL_ERROR_INVALID_ADDR
    vm_write32(state_ea, static_cast<u32>(MLB_NET_CTL_STATE_IP_OBTAINED));
    static int logged = 0;
    if (!logged || online_trace()) {
        std::printf("[mlb16_online] cellNetCtlGetState() -> IPObtained\n");
        logged = 1;
    }
    return MLB_CELL_OK;
}

s32 mlb_cellNetCtlNetStartDialogLoadAsync(const void* /*param*/) {
    std::printf("[mlb16_online] cellNetCtlNetStartDialogLoadAsync() -> online\n");
    broadcast_netstart(MLB_NETSTART_LOADED);
    broadcast_netstart(MLB_NETSTART_FINISHED);
    return MLB_CELL_OK;
}

s32 mlb_cellNetCtlNetStartDialogUnloadAsync(void* result_ptr) {
    u32 res_ea = to_ea(result_ptr);
    if (res_ea) {
        vm_write32(res_ea + 4, 0u); // result = 0 (connected)
    }
    std::printf("[mlb16_online] cellNetCtlNetStartDialogUnloadAsync() -> connected (0)\n");
    broadcast_netstart(MLB_NETSTART_UNLOADED);
    return MLB_CELL_OK;
}

// ---------------------------------------------------------------------------
// sceNp overrides (local signed-in PSN identity + deterministic local ticket)
// ---------------------------------------------------------------------------
struct NpState {
    std::mutex mu;
    u32        mgr_cb_opd = 0;
    u32        mgr_cb_arg = 0;
    std::vector<uint8_t> ticket;
};

NpState& np_state() {
    static NpState st;
    return st;
}

std::vector<uint8_t> build_local_ticket() {
    // 256-byte deterministic local ticket containing marker + online ID.
    // The server base64-decodes it (or accepts any valid ticket) during mlb_login.login.
    std::vector<uint8_t> buf(256, 0);
    const std::string id = online_id();
    const char magic[] = "MLB16LOCAL\0TICKET";
    std::memcpy(buf.data(), magic, sizeof(magic) - 1);
    const uint32_t ver = 0x00020100u;
    buf[24] = static_cast<uint8_t>(ver >> 24);
    buf[25] = static_cast<uint8_t>(ver >> 16);
    buf[26] = static_cast<uint8_t>(ver >> 8);
    buf[27] = static_cast<uint8_t>(ver);
    const size_t copy_len = std::min(id.size(), size_t(16));
    std::memcpy(buf.data() + 32, id.data(), copy_len);
    const char svc[] = "UP9000-BCUS01089_00";
    std::memcpy(buf.data() + 64, svc, sizeof(svc) - 1);
    const char region[] = "us\0en";
    std::memcpy(buf.data() + 96, region, sizeof(region) - 1);
    return buf;
}

s32 mlb_sceNpManagerGetStatus(void* status_ptr) {
    u32 ea = to_ea(status_ptr);
    if (!ea) return MLB_NP_ERR_INVALID_ARG;
    vm_write32(ea, static_cast<u32>(MLB_NP_STATUS_ONLINE));
    static int logged = 0;
    if (!logged) {
        std::printf("[mlb16_online] sceNpManagerGetStatus() -> ONLINE\n");
        logged = 1;
    }
    return MLB_CELL_OK;
}

s32 mlb_sceNpManagerRegisterCallback(void* cb_opd, void* arg) {
    u32 opd = to_ea(cb_opd);
    u32 arg_ea = to_ea(arg);
    {
        std::lock_guard<std::mutex> lock(np_state().mu);
        np_state().mgr_cb_opd = opd;
        np_state().mgr_cb_arg = arg_ea;
    }
    std::printf("[mlb16_online] sceNpManagerRegisterCallback(opd=0x%08X, arg=0x%08X) -> queueing ONLINE\n",
                opd, arg_ea);
    if (opd) {
        const u64 args[8] = { static_cast<u64>(MLB_NP_STATUS_ONLINE), 0, arg_ea, 0, 0, 0, 0, 0 };
        cellSysutilQueueGuestCallbackArgs(opd, args);
    }
    return MLB_CELL_OK;
}

s32 mlb_sceNpManagerUnregisterCallback(void) {
    std::lock_guard<std::mutex> lock(np_state().mu);
    np_state().mgr_cb_opd = 0;
    np_state().mgr_cb_arg = 0;
    return MLB_CELL_OK;
}

s32 mlb_sceNpManagerGetNpId(void* npid_ptr) {
    u32 ea = to_ea(npid_ptr);
    if (!ea) return MLB_NP_ERR_INVALID_ARG;
    char* dst = guest_char_ptr(ea);
    std::memset(dst, 0, 36); // sizeof(SceNpId) = 20 + 8 + 8 = 36
    const std::string id = online_id();
    std::memcpy(dst, id.data(), std::min(id.size(), size_t(MLB_NP_ONLINEID_MAX)));
    if (online_trace()) std::printf("[mlb16_online] sceNpManagerGetNpId() -> \"%s\"\n", id.c_str());
    return MLB_CELL_OK;
}

s32 mlb_sceNpManagerRequestTicket2(u32 /*npId*/, u32 /*version*/, u32 /*serviceId*/,
                                   u32 /*cookie*/, u32 /*cookieSize*/,
                                   u32 /*entitlementId*/, u32 /*consumedCount*/) {
    u32 opd = 0;
    u32 arg_ea = 0;
    u32 tsize = 0;
    {
        std::lock_guard<std::mutex> lock(np_state().mu);
        np_state().ticket = build_local_ticket();
        tsize = static_cast<u32>(np_state().ticket.size());
        opd = np_state().mgr_cb_opd;
        arg_ea = np_state().mgr_cb_arg;
    }
    std::printf("[mlb16_online] sceNpManagerRequestTicket2() -> GOT_TICKET (%u bytes)\n", tsize);
    if (opd) {
        const u64 args[8] = { MLB_NP_EVENT_GOT_TICKET, static_cast<u64>(tsize), arg_ea, 0, 0, 0, 0, 0 };
        cellSysutilQueueGuestCallbackArgs(opd, args);
    }
    return MLB_CELL_OK;
}

s32 mlb_sceNpManagerGetTicket(void* buf_ptr, void* size_ptr) {
    u32 buf_ea = to_ea(buf_ptr);
    u32 size_ea = to_ea(size_ptr);
    if (!size_ea) return MLB_NP_ERR_INVALID_ARG;

    std::lock_guard<std::mutex> lock(np_state().mu);
    if (np_state().ticket.empty()) {
        np_state().ticket = build_local_ticket();
    }
    const u32 tsize = static_cast<u32>(np_state().ticket.size());
    const u32 cap = vm_read32(size_ea);
    if (buf_ea && cap > 0) {
        const u32 copy_len = std::min(cap, tsize);
        vm_note_host_write(vm_base + buf_ea, copy_len);
        std::memcpy(vm_base + buf_ea, np_state().ticket.data(), copy_len);
    }
    vm_write32(size_ea, tsize);
    if (online_trace()) std::printf("[mlb16_online] sceNpManagerGetTicket(cap=%u) -> %u bytes\n", cap, tsize);
    return MLB_CELL_OK;
}

s32 mlb_sceNpManagerGetNetworkTime(void* tick_ptr) {
    u32 ea = to_ea(tick_ptr);
    if (!ea) return MLB_NP_ERR_INVALID_ARG;
    const u64 unix_us = static_cast<u64>(std::time(nullptr)) * 1000000ULL;
    vm_write64(ea, unix_us + 62135596800000000ULL);
    return MLB_CELL_OK;
}

s32 mlb_sceNpManagerGetEntitlementIdList(void* /*entIdList*/, u32 /*entIdListNum*/) {
    return 0;
}

s32 mlb_sceNpManagerGetContentRatingFlag(void* restricted_ptr, void* age_ptr) {
    u32 r_ea = to_ea(restricted_ptr);
    u32 a_ea = to_ea(age_ptr);
    if (r_ea) vm_write32(r_ea, 0u);
    if (a_ea) vm_write32(a_ea, 25u);
    return MLB_CELL_OK;
}

s32 mlb_sceNpManagerGetChatRestrictionFlag(void* restricted_ptr) {
    u32 r_ea = to_ea(restricted_ptr);
    if (r_ea) vm_write32(r_ea, 0u);
    return MLB_CELL_OK;
}

s32 mlb_np_ok(void) { return MLB_CELL_OK; }
s32 mlb_np_not_found(void) { return MLB_NP_ERR_NO_SUCH_ENTRY; }

// ---------------------------------------------------------------------------
// cellSsl / cellHttps overrides
// ---------------------------------------------------------------------------
s32 mlb_ssl_ok(void) { return MLB_CELL_OK; }

s32 mlb_cellSslCertificateLoader(u64 /*flags*/, void* buffer, u32 size, void* required_ptr) {
    const u32 req_val = 16u;
    u32 buf_ea = to_ea(buffer);
    u32 req_ea = to_ea(required_ptr);
    if (buf_ea && size > 0) {
        const u32 n = std::min(size, req_val);
        vm_note_host_write(vm_base + buf_ea, n);
        std::memset(vm_base + buf_ea, 0, n);
    }
    if (req_ea) vm_write32(req_ea, req_val);
    return MLB_CELL_OK;
}

// ---------------------------------------------------------------------------
// cellHttpUtil overrides (exact PS3 SDK ABI)
// ---------------------------------------------------------------------------
struct ParsedUri {
    std::string scheme;
    std::string hostname;
    std::string username;
    std::string password;
    std::string path;
    u32         port = 0;
};

ParsedUri parse_uri_string(const std::string& url) {
    ParsedUri out;
    size_t pos = 0;

    size_t sep = url.find("://");
    if (sep != std::string::npos) {
        out.scheme = url.substr(0, sep);
        pos = sep + 3;
    }

    size_t slash = url.find('/', pos);
    size_t qmark = url.find('?', pos);
    size_t hash  = url.find('#', pos);
    size_t auth_end = std::min({slash, qmark, hash, url.size()});

    std::string authority = url.substr(pos, auth_end - pos);
    size_t at = authority.rfind('@');
    if (at != std::string::npos) {
        std::string userinfo = authority.substr(0, at);
        authority = authority.substr(at + 1);
        size_t ucol = userinfo.find(':');
        if (ucol != std::string::npos) {
            out.username = userinfo.substr(0, ucol);
            out.password = userinfo.substr(ucol + 1);
        } else {
            out.username = userinfo;
        }
    }

    if (!authority.empty() && authority.front() == '[') {
        size_t close_br = authority.find(']');
        if (close_br != std::string::npos) {
            out.hostname = authority.substr(1, close_br - 1);
            if (close_br + 1 < authority.size() && authority[close_br + 1] == ':') {
                out.port = static_cast<u32>(std::strtoul(authority.c_str() + close_br + 2, nullptr, 10));
            }
        } else {
            out.hostname = authority;
        }
    } else {
        size_t pcol = authority.rfind(':');
        if (pcol != std::string::npos) {
            out.hostname = authority.substr(0, pcol);
            out.port = static_cast<u32>(std::strtoul(authority.c_str() + pcol + 1, nullptr, 10));
        } else {
            out.hostname = authority;
        }
    }

    if (out.port == 0) {
        if (iequals(out.scheme, "https")) out.port = 443;
        else if (iequals(out.scheme, "http")) out.port = 80;
    }

    // PS3 SDK CellHttpUri has NO separate query field: keep "?query" in path!
    if (auth_end < url.size()) {
        size_t frag = url.find('#', auth_end);
        std::string tail = url.substr(auth_end, (frag == std::string::npos) ? std::string::npos : (frag - auth_end));
        if (tail.empty()) out.path = "/";
        else if (tail.front() == '?') out.path = "/" + tail;
        else out.path = tail;
    } else {
        out.path = "/";
    }

    return out;
}

s32 mlb_cellHttpUtilParseUri(void* uri_ptr, const void* str_ptr,
                             void* pool_ptr, u32 poolSize, void* required_ptr) {
    u32 uri_ea = to_ea(uri_ptr);
    u32 str_ea = to_ea(str_ptr);
    u32 pool_ea = to_ea(pool_ptr);
    u32 req_ea = to_ea(required_ptr);
    if (!str_ea) return MLB_HTTP_UTIL_ERR_INVALID_PARAM;

    const std::string url = read_guest_string(str_ea);
    const ParsedUri p = parse_uri_string(url);

    const bool has_user = !p.username.empty();
    const bool has_pass = !p.password.empty();
    const u32 need =
        static_cast<u32>(p.scheme.size() + 1) +
        static_cast<u32>(p.hostname.size() + 1) +
        (has_user ? static_cast<u32>(p.username.size() + 1) : 0u) +
        (has_pass ? static_cast<u32>(p.password.size() + 1) : 0u) +
        static_cast<u32>(p.path.size() + 1);

    if (req_ea) vm_write32(req_ea, need);
    if (!pool_ea) {
        return MLB_CELL_OK;
    }
    if (!uri_ea) return MLB_HTTP_UTIL_ERR_INVALID_PARAM;
    if (poolSize < need) return MLB_HTTP_UTIL_ERR_NO_BUFFER;

    u32 cursor = pool_ea;
    auto push_str = [&](const std::string& s) -> u32 {
        u32 ea = cursor;
        const u32 sz = static_cast<u32>(s.size() + 1);
        vm_note_host_write(vm_base + ea, sz);
        std::memcpy(vm_base + ea, s.c_str(), sz);
        cursor += sz;
        return ea;
    };

    const u32 scheme_ea = push_str(p.scheme);
    const u32 host_ea   = push_str(p.hostname);
    const u32 user_ea   = has_user ? push_str(p.username) : 0u;
    const u32 pass_ea   = has_pass ? push_str(p.password) : 0u;
    const u32 path_ea   = push_str(p.path);

    vm_write32(uri_ea + 0,  scheme_ea);
    vm_write32(uri_ea + 4,  host_ea);
    vm_write32(uri_ea + 8,  user_ea);
    vm_write32(uri_ea + 12, pass_ea);
    vm_write32(uri_ea + 16, path_ea);
    vm_write32(uri_ea + 20, p.port);
    vm_write32(uri_ea + 24, 0u);

    if (online_trace()) {
        std::printf("[mlb16_online] ParseUri(\"%s\") -> scheme=%s host=%s port=%u path=%s\n",
                    url.c_str(), p.scheme.c_str(), p.hostname.c_str(), p.port, p.path.c_str());
    }
    return MLB_CELL_OK;
}

s32 mlb_cellHttpUtilBase64Encoder(void* out_ptr, const void* in_ptr, u32 len) {
    u32 out_ea = to_ea(out_ptr);
    u32 in_ea  = to_ea(in_ptr);
    if (!out_ea || (!in_ea && len > 0)) return MLB_HTTP_UTIL_ERR_INVALID_PARAM;
    const std::string enc = base64_encode(len ? (vm_base + in_ea) : nullptr, len);
    vm_note_host_write(vm_base + out_ea, static_cast<u32>(enc.size() + 1));
    std::memcpy(vm_base + out_ea, enc.c_str(), enc.size() + 1);
    return MLB_CELL_OK;
}

// ---------------------------------------------------------------------------
// cellHttp overrides (thread-safe Winsock2 HTTP/1.1 client with loopback redirect)
// ---------------------------------------------------------------------------
struct HttpHeaderPair {
    std::string name;
    std::string value;
};

struct HttpClient {
    bool        in_use = false;
    u32         recv_timeout = 30000000;
    u32         send_timeout = 30000000;
    u32         conn_timeout = 30000000;
    s32         cookie_status = 1;
    s32         auto_redirect = 1;
    s32         keep_alive = 0;
    s32         pipeline = 0;
    s32         http_major = 1;
    s32         http_minor = 1;
    s32         auto_auth = 0;
    s32         auth_cache = 0;
    std::string user_agent;
};

struct HttpTrans {
    bool        in_use = false;
    u32         client_id = 0;
    std::string method;
    std::string orig_scheme;
    std::string orig_host;
    u32         orig_port = 80;
    std::string path;
    std::string target_host;
    u16         target_port = 80;
    u64         req_content_length = 0;
    bool        req_content_length_set = false;
    bool        req_headers_sent = false;
    u64         req_bytes_sent = 0;
    bool        aborted = false;

    std::vector<HttpHeaderPair> req_headers;
    std::vector<HttpHeaderPair> resp_headers;

    mlb_sock_t  sock = MLB_INVALID_SOCK;
    bool        headers_parsed = false;
    s32         status_code = 0;
    bool        content_length_known = false;
    u64         content_length = 0;
    u64         body_received = 0;
    bool        eof_reached = false;
    std::string hdr_buf;
    std::string body_overflow;
    size_t      body_overflow_pos = 0;

    void close_socket() {
        if (sock != MLB_INVALID_SOCK) {
            mlb_close_sock(sock);
            sock = MLB_INVALID_SOCK;
        }
        headers_parsed = false;
        status_code = 0;
        content_length_known = false;
        content_length = 0;
        body_received = 0;
        eof_reached = false;
        req_headers_sent = false;
        req_bytes_sent = 0;
        hdr_buf.clear();
        body_overflow.clear();
        body_overflow_pos = 0;
        resp_headers.clear();
    }
};

struct HttpState {
    std::mutex mu;
    bool       initialized = false;
#ifdef _WIN32
    bool       wsa_started = false;
#endif
    HttpClient clients[MLB_HTTP_MAX_CLIENTS];
    HttpTrans  trans[MLB_HTTP_MAX_TRANSACTIONS];
};

HttpState& http_state() {
    static HttpState st;
    return st;
}

void apply_sock_timeout(mlb_sock_t sock, bool send_dir, u32 usec) {
    if (sock == MLB_INVALID_SOCK) return;
#ifdef _WIN32
    DWORD ms = usec / 1000;
    if (ms == 0 && usec > 0) ms = 1;
    setsockopt(sock, SOL_SOCKET, send_dir ? SO_SNDTIMEO : SO_RCVTIMEO,
               reinterpret_cast<const char*>(&ms), sizeof(ms));
#else
    struct timeval tv{};
    tv.tv_sec = usec / 1000000;
    tv.tv_usec = usec % 1000000;
    setsockopt(sock, SOL_SOCKET, send_dir ? SO_SNDTIMEO : SO_RCVTIMEO,
               &tv, sizeof(tv));
#endif
}

bool send_all(mlb_sock_t sock, const char* data, size_t len) {
    size_t sent = 0;
    while (sent < len) {
        int n = send(sock, data + sent, static_cast<int>(len - sent), 0);
        if (n <= 0) return false;
        sent += static_cast<size_t>(n);
    }
    return true;
}

bool parse_response_headers(HttpTrans& t, size_t hdr_end_pos) {
    const std::string header_block = t.hdr_buf.substr(0, hdr_end_pos);
    const size_t first_nl = header_block.find('\n');
    const std::string status_line = (first_nl == std::string::npos)
        ? header_block
        : header_block.substr(0, first_nl);

    int major = 0, minor = 0, status = 0;
    if (std::sscanf(status_line.c_str(), "HTTP/%d.%d %d", &major, &minor, &status) < 3) {
        std::printf("[mlb16_online] HTTP bad status line: %s\n", status_line.c_str());
        return false;
    }
    t.status_code = status;
    t.resp_headers.clear();
    t.content_length_known = false;
    t.content_length = 0;

    if (first_nl != std::string::npos) {
        size_t pos = first_nl + 1;
        while (pos < header_block.size()) {
            size_t nl = header_block.find('\n', pos);
            std::string line = (nl == std::string::npos)
                ? header_block.substr(pos)
                : header_block.substr(pos, nl - pos);
            if (!line.empty() && line.back() == '\r') line.pop_back();
            size_t col = line.find(':');
            if (col != std::string::npos && col > 0) {
                std::string k = trim_copy(line.substr(0, col));
                std::string v = trim_copy(line.substr(col + 1));
                if (iequals(k, "Content-Length")) {
                    t.content_length = static_cast<u64>(std::strtoull(v.c_str(), nullptr, 10));
                    t.content_length_known = true;
                }
                t.resp_headers.push_back({std::move(k), std::move(v)});
            }
            if (nl == std::string::npos) break;
            pos = nl + 1;
        }
    }

    const size_t body_start = hdr_end_pos + 4;
    if (body_start < t.hdr_buf.size()) {
        t.body_overflow = t.hdr_buf.substr(body_start);
        t.body_overflow_pos = 0;
    }
    t.headers_parsed = true;
    return true;
}

s32 ensure_headers_read_locked(HttpTrans& t) {
    if (t.headers_parsed) return MLB_CELL_OK;
    if (t.aborted) return MLB_HTTP_ERR_ABORTED;
    if (t.sock == MLB_INVALID_SOCK) return MLB_HTTP_ERR_CONN_FAILED;

    char chunk[4096];
    while (t.hdr_buf.size() < 65536) {
        int n = recv(t.sock, chunk, sizeof(chunk), 0);
        if (n <= 0) {
            t.close_socket();
            return MLB_HTTP_ERR_RECV_FAILED;
        }
        t.hdr_buf.append(chunk, static_cast<size_t>(n));
        size_t end_pos = t.hdr_buf.find("\r\n\r\n");
        if (end_pos != std::string::npos) {
            if (!parse_response_headers(t, end_pos)) {
                t.close_socket();
                return MLB_HTTP_ERR_RECV_FAILED;
            }
            if (online_trace()) {
                std::printf("[mlb16_online] HTTP <- %d %s (clen=%llu, known=%d)\n",
                            t.status_code, t.path.c_str(),
                            static_cast<unsigned long long>(t.content_length),
                            t.content_length_known ? 1 : 0);
            }
            return MLB_CELL_OK;
        }
    }
    t.close_socket();
    return MLB_HTTP_ERR_RECV_FAILED;
}

s32 lookup_header_to_guest(const std::vector<HttpHeaderPair>& headers,
                           u32 header_ea, u32 name_ea,
                           u32 pool_ea, u32 pool_size, u32 req_ea) {
    if (!name_ea) return MLB_HTTP_ERR_INVALID_PARAM;
    const std::string target = read_guest_string(name_ea);

    const HttpHeaderPair* found = nullptr;
    for (const auto& h : headers) {
        if (iequals(h.name, target)) {
            found = &h;
            break;
        }
    }
    if (!found) {
        if (req_ea) vm_write32(req_ea, 0u);
        if (header_ea) {
            vm_write32(header_ea + 0, 0u);
            vm_write32(header_ea + 4, 0u);
        }
        return MLB_CELL_OK;
    }

    const u32 nlen = static_cast<u32>(found->name.size() + 1);
    const u32 vlen = static_cast<u32>(found->value.size() + 1);
    const u32 need = nlen + vlen;
    if (req_ea) vm_write32(req_ea, need);
    if (!pool_ea) return MLB_CELL_OK;
    if (pool_size < need) return MLB_HTTP_ERR_NO_BUFFER;

    const u32 out_name_ea = pool_ea;
    const u32 out_val_ea  = pool_ea + nlen;
    vm_note_host_write(vm_base + out_name_ea, nlen);
    std::memcpy(vm_base + out_name_ea, found->name.c_str(), nlen);
    vm_note_host_write(vm_base + out_val_ea, vlen);
    std::memcpy(vm_base + out_val_ea, found->value.c_str(), vlen);

    if (header_ea) {
        vm_write32(header_ea + 0, out_name_ea);
        vm_write32(header_ea + 4, out_val_ea);
    }
    return MLB_CELL_OK;
}

s32 mlb_cellHttpInit(void* /*pool*/, u32 poolSize) {
    auto& st = http_state();
    std::lock_guard<std::mutex> lock(st.mu);
#ifdef _WIN32
    if (!st.wsa_started) {
        WSADATA wsa{};
        if (WSAStartup(MAKEWORD(2, 2), &wsa) != 0) {
            return static_cast<s32>(0x807101FFu);
        }
        st.wsa_started = true;
    }
#endif
    for (auto& c : st.clients) c = HttpClient{};
    for (auto& t : st.trans) { t.close_socket(); t = HttpTrans{}; }
    st.initialized = true;
    std::printf("[mlb16_online] cellHttpInit(poolSize=%u) -> redirect target %s:%u\n",
                poolSize, server_host().c_str(), static_cast<unsigned>(server_port()));
    return MLB_CELL_OK;
}

s32 mlb_cellHttpEnd(void) {
    auto& st = http_state();
    std::lock_guard<std::mutex> lock(st.mu);
    for (auto& t : st.trans) { t.close_socket(); t = HttpTrans{}; }
    for (auto& c : st.clients) c = HttpClient{};
    st.initialized = false;
    return MLB_CELL_OK;
}

s32 mlb_cellHttpCreateClient(void* clientId_ptr) {
    auto& st = http_state();
    std::lock_guard<std::mutex> lock(st.mu);
    if (!st.initialized) return MLB_HTTP_ERR_NOT_INIT;
    u32 id_ea = to_ea(clientId_ptr);
    if (!id_ea) return MLB_HTTP_ERR_INVALID_PARAM;

    for (u32 i = 0; i < MLB_HTTP_MAX_CLIENTS; ++i) {
        if (!st.clients[i].in_use) {
            st.clients[i] = HttpClient{};
            st.clients[i].in_use = true;
            vm_write32(id_ea, i);
            if (online_trace()) std::printf("[mlb16_online] cellHttpCreateClient() -> %u\n", i);
            return MLB_CELL_OK;
        }
    }
    return MLB_HTTP_ERR_NO_MEMORY;
}

s32 mlb_cellHttpDestroyClient(u32 clientId) {
    auto& st = http_state();
    std::lock_guard<std::mutex> lock(st.mu);
    if (!st.initialized) return MLB_HTTP_ERR_NOT_INIT;
    if (clientId >= MLB_HTTP_MAX_CLIENTS || !st.clients[clientId].in_use) return MLB_HTTP_ERR_NOT_FOUND;
    for (auto& t : st.trans) {
        if (t.in_use && t.client_id == clientId) {
            t.close_socket();
            t = HttpTrans{};
        }
    }
    st.clients[clientId] = HttpClient{};
    return MLB_CELL_OK;
}

s32 mlb_cellHttpClientCloseAllConnections(u32 clientId) {
    auto& st = http_state();
    std::lock_guard<std::mutex> lock(st.mu);
    if (!st.initialized) return MLB_HTTP_ERR_NOT_INIT;
    if (clientId >= MLB_HTTP_MAX_CLIENTS || !st.clients[clientId].in_use) return MLB_HTTP_ERR_NOT_FOUND;
    for (auto& t : st.trans) {
        if (t.in_use && t.client_id == clientId) t.close_socket();
    }
    return MLB_CELL_OK;
}

s32 mlb_cellHttpClientSetOk(void) { return MLB_CELL_OK; }

s32 mlb_cellHttpClientSetRecvTimeout(u32 cid, u32 usec) {
    auto& st = http_state(); std::lock_guard<std::mutex> lock(st.mu);
    if (cid < MLB_HTTP_MAX_CLIENTS && st.clients[cid].in_use) st.clients[cid].recv_timeout = usec;
    return MLB_CELL_OK;
}
s32 mlb_cellHttpClientSetSendTimeout(u32 cid, u32 usec) {
    auto& st = http_state(); std::lock_guard<std::mutex> lock(st.mu);
    if (cid < MLB_HTTP_MAX_CLIENTS && st.clients[cid].in_use) st.clients[cid].send_timeout = usec;
    return MLB_CELL_OK;
}
s32 mlb_cellHttpClientSetConnTimeout(u32 cid, u32 usec) {
    auto& st = http_state(); std::lock_guard<std::mutex> lock(st.mu);
    if (cid < MLB_HTTP_MAX_CLIENTS && st.clients[cid].in_use) st.clients[cid].conn_timeout = usec;
    return MLB_CELL_OK;
}
s32 mlb_cellHttpClientSetCookieStatus(u32 cid, s32 v) {
    auto& st = http_state(); std::lock_guard<std::mutex> lock(st.mu);
    if (cid < MLB_HTTP_MAX_CLIENTS && st.clients[cid].in_use) st.clients[cid].cookie_status = v;
    return MLB_CELL_OK;
}
s32 mlb_cellHttpClientGetCookieStatus(u32 cid, void* out_ptr) {
    auto& st = http_state(); std::lock_guard<std::mutex> lock(st.mu);
    u32 ea = to_ea(out_ptr);
    if (ea && cid < MLB_HTTP_MAX_CLIENTS && st.clients[cid].in_use)
        vm_write32(ea, static_cast<u32>(st.clients[cid].cookie_status));
    return MLB_CELL_OK;
}
s32 mlb_cellHttpClientSetAutoRedirect(u32 cid, s32 v) {
    auto& st = http_state(); std::lock_guard<std::mutex> lock(st.mu);
    if (cid < MLB_HTTP_MAX_CLIENTS && st.clients[cid].in_use) st.clients[cid].auto_redirect = v;
    return MLB_CELL_OK;
}
s32 mlb_cellHttpClientGetAutoRedirect(u32 cid, void* out_ptr) {
    auto& st = http_state(); std::lock_guard<std::mutex> lock(st.mu);
    u32 ea = to_ea(out_ptr);
    if (ea && cid < MLB_HTTP_MAX_CLIENTS && st.clients[cid].in_use)
        vm_write32(ea, static_cast<u32>(st.clients[cid].auto_redirect));
    return MLB_CELL_OK;
}
s32 mlb_cellHttpClientSetKeepAlive(u32 cid, s32 v) {
    auto& st = http_state(); std::lock_guard<std::mutex> lock(st.mu);
    if (cid < MLB_HTTP_MAX_CLIENTS && st.clients[cid].in_use) st.clients[cid].keep_alive = v;
    return MLB_CELL_OK;
}
s32 mlb_cellHttpClientGetKeepAlive(u32 cid, void* out_ptr) {
    auto& st = http_state(); std::lock_guard<std::mutex> lock(st.mu);
    u32 ea = to_ea(out_ptr);
    if (ea && cid < MLB_HTTP_MAX_CLIENTS && st.clients[cid].in_use)
        vm_write32(ea, static_cast<u32>(st.clients[cid].keep_alive));
    return MLB_CELL_OK;
}
s32 mlb_cellHttpClientSetPipeline(u32 cid, s32 v) {
    auto& st = http_state(); std::lock_guard<std::mutex> lock(st.mu);
    if (cid < MLB_HTTP_MAX_CLIENTS && st.clients[cid].in_use) st.clients[cid].pipeline = v;
    return MLB_CELL_OK;
}
s32 mlb_cellHttpClientGetPipeline(u32 cid, void* out_ptr) {
    auto& st = http_state(); std::lock_guard<std::mutex> lock(st.mu);
    u32 ea = to_ea(out_ptr);
    if (ea && cid < MLB_HTTP_MAX_CLIENTS && st.clients[cid].in_use)
        vm_write32(ea, static_cast<u32>(st.clients[cid].pipeline));
    return MLB_CELL_OK;
}
s32 mlb_cellHttpClientSetVersion(u32 cid, u32 major, u32 minor) {
    auto& st = http_state(); std::lock_guard<std::mutex> lock(st.mu);
    if (cid < MLB_HTTP_MAX_CLIENTS && st.clients[cid].in_use) {
        st.clients[cid].http_major = static_cast<s32>(major);
        st.clients[cid].http_minor = static_cast<s32>(minor);
    }
    return MLB_CELL_OK;
}
s32 mlb_cellHttpClientGetVersion(u32 cid, void* major_ptr, void* minor_ptr) {
    auto& st = http_state(); std::lock_guard<std::mutex> lock(st.mu);
    if (cid < MLB_HTTP_MAX_CLIENTS && st.clients[cid].in_use) {
        if (to_ea(major_ptr)) vm_write32(to_ea(major_ptr), static_cast<u32>(st.clients[cid].http_major));
        if (to_ea(minor_ptr)) vm_write32(to_ea(minor_ptr), static_cast<u32>(st.clients[cid].http_minor));
    }
    return MLB_CELL_OK;
}
s32 mlb_cellHttpClientSetAutoAuthentication(u32 cid, s32 v) {
    auto& st = http_state(); std::lock_guard<std::mutex> lock(st.mu);
    if (cid < MLB_HTTP_MAX_CLIENTS && st.clients[cid].in_use) st.clients[cid].auto_auth = v;
    return MLB_CELL_OK;
}
s32 mlb_cellHttpClientGetAutoAuthentication(u32 cid, void* out_ptr) {
    auto& st = http_state(); std::lock_guard<std::mutex> lock(st.mu);
    u32 ea = to_ea(out_ptr);
    if (ea && cid < MLB_HTTP_MAX_CLIENTS && st.clients[cid].in_use)
        vm_write32(ea, static_cast<u32>(st.clients[cid].auto_auth));
    return MLB_CELL_OK;
}
s32 mlb_cellHttpClientSetAuthenticationCacheStatus(u32 cid, s32 v) {
    auto& st = http_state(); std::lock_guard<std::mutex> lock(st.mu);
    if (cid < MLB_HTTP_MAX_CLIENTS && st.clients[cid].in_use) st.clients[cid].auth_cache = v;
    return MLB_CELL_OK;
}
s32 mlb_cellHttpClientGetAuthenticationCacheStatus(u32 cid, void* out_ptr) {
    auto& st = http_state(); std::lock_guard<std::mutex> lock(st.mu);
    u32 ea = to_ea(out_ptr);
    if (ea && cid < MLB_HTTP_MAX_CLIENTS && st.clients[cid].in_use)
        vm_write32(ea, static_cast<u32>(st.clients[cid].auth_cache));
    return MLB_CELL_OK;
}
s32 mlb_cellHttpClientSetUserAgent(u32 cid, const void* ua_ptr) {
    auto& st = http_state(); std::lock_guard<std::mutex> lock(st.mu);
    if (cid < MLB_HTTP_MAX_CLIENTS && st.clients[cid].in_use && to_ea(ua_ptr))
        st.clients[cid].user_agent = read_guest_string(to_ea(ua_ptr));
    return MLB_CELL_OK;
}
s32 mlb_cellHttpClientGetUserAgent(u32 cid, void* out_ptr, void* pool_ptr, u32 poolSize, void* req_ptr) {
    auto& st = http_state(); std::lock_guard<std::mutex> lock(st.mu);
    if (cid >= MLB_HTTP_MAX_CLIENTS || !st.clients[cid].in_use) return MLB_HTTP_ERR_NOT_FOUND;
    const u32 need = static_cast<u32>(st.clients[cid].user_agent.size() + 1);
    if (to_ea(req_ptr)) vm_write32(to_ea(req_ptr), need);
    u32 pool_ea = to_ea(pool_ptr);
    if (!pool_ea) return MLB_CELL_OK;
    if (poolSize < need) return MLB_HTTP_ERR_NO_BUFFER;
    vm_note_host_write(vm_base + pool_ea, need);
    std::memcpy(vm_base + pool_ea, st.clients[cid].user_agent.c_str(), need);
    if (to_ea(out_ptr)) vm_write32(to_ea(out_ptr), pool_ea);
    return MLB_CELL_OK;
}
s32 mlb_cellHttpClientGetProxy(u32 /*cid*/, void* /*uri*/, void* /*pool*/, u32 /*poolSize*/, void* req_ptr) {
    if (to_ea(req_ptr)) vm_write32(to_ea(req_ptr), 0u);
    return MLB_CELL_OK;
}

s32 mlb_cellHttpCreateTransaction(void* transId_ptr, u32 clientId,
                                  const void* method_ptr, const void* uri_ptr) {
    auto& st = http_state();
    std::lock_guard<std::mutex> lock(st.mu);
    if (!st.initialized) return MLB_HTTP_ERR_NOT_INIT;

    u32 trans_ea  = to_ea(transId_ptr);
    u32 method_ea = to_ea(method_ptr);
    u32 uri_ea    = to_ea(uri_ptr);
    if (!trans_ea || !method_ea || !uri_ea) return MLB_HTTP_ERR_INVALID_PARAM;
    if (clientId >= MLB_HTTP_MAX_CLIENTS || !st.clients[clientId].in_use) return MLB_HTTP_ERR_NOT_FOUND;

    const u32 ea_scheme = vm_read32(uri_ea + 0);
    const u32 ea_host   = vm_read32(uri_ea + 4);
    const u32 ea_path   = vm_read32(uri_ea + 16);
    const u32 port      = vm_read32(uri_ea + 20);

    for (u32 i = 0; i < MLB_HTTP_MAX_TRANSACTIONS; ++i) {
        if (!st.trans[i].in_use) {
            HttpTrans& t = st.trans[i];
            t.close_socket();
            t = HttpTrans{};
            t.in_use      = true;
            t.client_id   = clientId;
            t.method      = read_guest_string(method_ea);
            t.orig_scheme = read_guest_string(ea_scheme);
            t.orig_host   = read_guest_string(ea_host);
            t.orig_port   = port ? port : (iequals(t.orig_scheme, "https") ? 443u : 80u);
            t.path        = ea_path ? read_guest_string(ea_path) : "/";
            if (t.path.empty()) t.path = "/";

            // Redirect every MLB 16 HTTP/HTTPS request to local loopback server.
            t.target_host = server_host();
            t.target_port = server_port();

            vm_write32(trans_ea, i);
            std::printf("[mlb16_online] HTTP %s %s://%s:%u%s -> %s:%u (trans=%u)\n",
                        t.method.c_str(),
                        t.orig_scheme.empty() ? "http" : t.orig_scheme.c_str(),
                        t.orig_host.c_str(), t.orig_port, t.path.c_str(),
                        t.target_host.c_str(), static_cast<unsigned>(t.target_port), i);
            return MLB_CELL_OK;
        }
    }
    return MLB_HTTP_ERR_NO_MEMORY;
}

s32 mlb_cellHttpDestroyTransaction(u32 transId) {
    auto& st = http_state();
    std::lock_guard<std::mutex> lock(st.mu);
    if (!st.initialized) return MLB_HTTP_ERR_NOT_INIT;
    if (transId >= MLB_HTTP_MAX_TRANSACTIONS || !st.trans[transId].in_use) return MLB_HTTP_ERR_NOT_FOUND;
    st.trans[transId].close_socket();
    st.trans[transId] = HttpTrans{};
    return MLB_CELL_OK;
}

s32 mlb_cellHttpRequestAddHeader(u32 transId, const void* header_ptr) {
    auto& st = http_state();
    std::lock_guard<std::mutex> lock(st.mu);
    if (!st.initialized) return MLB_HTTP_ERR_NOT_INIT;
    if (transId >= MLB_HTTP_MAX_TRANSACTIONS || !st.trans[transId].in_use) return MLB_HTTP_ERR_NOT_FOUND;
    u32 header_ea = to_ea(header_ptr);
    if (!header_ea) return MLB_HTTP_ERR_INVALID_PARAM;

    const u32 name_ea = vm_read32(header_ea + 0);
    const u32 val_ea  = vm_read32(header_ea + 4);
    if (!name_ea) return MLB_HTTP_ERR_INVALID_PARAM;

    std::string k = read_guest_string(name_ea);
    std::string v = read_guest_string(val_ea);
    if (online_trace()) {
        std::printf("[mlb16_online]   ReqHdr[%u]: %s: %s\n", transId, k.c_str(), v.c_str());
    }
    st.trans[transId].req_headers.push_back({std::move(k), std::move(v)});
    return MLB_CELL_OK;
}

s32 mlb_cellHttpRequestGetHeader(u32 transId, void* header_ptr, const void* name_ptr,
                                 void* pool_ptr, u32 poolSize, void* req_ptr) {
    auto& st = http_state();
    std::lock_guard<std::mutex> lock(st.mu);
    if (!st.initialized) return MLB_HTTP_ERR_NOT_INIT;
    if (transId >= MLB_HTTP_MAX_TRANSACTIONS || !st.trans[transId].in_use) return MLB_HTTP_ERR_NOT_FOUND;
    return lookup_header_to_guest(st.trans[transId].req_headers,
                                  to_ea(header_ptr), to_ea(name_ptr),
                                  to_ea(pool_ptr), poolSize, to_ea(req_ptr));
}

s32 mlb_cellHttpRequestSetContentLength(u32 transId, u64 length) {
    auto& st = http_state();
    std::lock_guard<std::mutex> lock(st.mu);
    if (!st.initialized) return MLB_HTTP_ERR_NOT_INIT;
    if (transId >= MLB_HTTP_MAX_TRANSACTIONS || !st.trans[transId].in_use) return MLB_HTTP_ERR_NOT_FOUND;
    st.trans[transId].req_content_length = length;
    st.trans[transId].req_content_length_set = true;
    return MLB_CELL_OK;
}

s32 mlb_cellHttpSendRequest(u32 transId, const void* buf_ptr, u32 size, void* sent_ptr) {
    u32 sent_ea = to_ea(sent_ptr);
    u32 buf_ea  = to_ea(buf_ptr);

    std::string target_host;
    u16         target_port = 0;
    u32         send_to_us = 30000000;
    u32         recv_to_us = 30000000;
    std::string req_head;
    std::vector<uint8_t> body_copy;
    mlb_sock_t existing_sock = MLB_INVALID_SOCK;
    bool is_continuation = false;
    bool defer_initial_body = false;

    {
        auto& st = http_state();
        std::lock_guard<std::mutex> lock(st.mu);
        if (!st.initialized) return MLB_HTTP_ERR_NOT_INIT;
        if (transId >= MLB_HTTP_MAX_TRANSACTIONS || !st.trans[transId].in_use) return MLB_HTTP_ERR_NOT_FOUND;
        HttpTrans& t = st.trans[transId];
        if (t.aborted) return MLB_HTTP_ERR_ABORTED;

        if (buf_ea && size > 0) {
            body_copy.resize(size);
            std::memcpy(body_copy.data(), vm_base + buf_ea, size);
        }

        if (t.req_headers_sent && t.sock != MLB_INVALID_SOCK) {
            // Streaming continuation: subsequent chunks of the same HTTP request body.
            is_continuation = true;
            existing_sock = t.sock;
        } else {
            t.close_socket();

            target_host = t.target_host;
            target_port = t.target_port;
            if (t.client_id < MLB_HTTP_MAX_CLIENTS) {
                send_to_us = st.clients[t.client_id].send_timeout;
                recv_to_us = st.clients[t.client_id].recv_timeout;
            }

            bool has_host = false, has_clen = false, has_conn = false;
            for (const auto& h : t.req_headers) {
                if (iequals(h.name, "Host")) has_host = true;
                else if (iequals(h.name, "Content-Length")) has_clen = true;
                else if (iequals(h.name, "Connection")) has_conn = true;
            }

            req_head.reserve(512 + t.req_headers.size() * 64);
            req_head += t.method + " " + t.path + " HTTP/1.1\r\n";
            if (!has_host) {
                req_head += "Host: " + (t.orig_host.empty() ? target_host : t.orig_host) + "\r\n";
            }
            req_head += "X-MLB16-Orig-Scheme: " + (t.orig_scheme.empty() ? "http" : t.orig_scheme) + "\r\n";
            if (!has_clen) {
                const bool is_body_method = iequals(t.method, "POST") || iequals(t.method, "PUT");
                if (t.req_content_length_set && (t.req_content_length > 0 || is_body_method)) {
                    const u64 cl = std::max<u64>(t.req_content_length, static_cast<u64>(size));
                    req_head += "Content-Length: " + std::to_string(cl) + "\r\n";
                    if (t.req_content_length > static_cast<u64>(size)) {
                        // In MLB 16 func_00723360 streaming upload state machine, if Call #1 finishes chunk1 (returning
                        // r30=2 instead of 1), the game skips loc_00712A38 and never loads chunk2!
                        // Send headers only and return *sent=0 so it re-enters loc_007129F4.
                        defer_initial_body = true;
                        body_copy.clear();
                    }
                } else if (size > 0 || is_body_method) {
                    req_head += "Content-Length: " + std::to_string(static_cast<u64>(size)) + "\r\n";
                }
            }
            if (!has_conn) {
                req_head += "Connection: close\r\n";
            }
            for (const auto& h : t.req_headers) {
                req_head += h.name + ": " + h.value + "\r\n";
            }
            req_head += "\r\n";
        }
    }

    if (is_continuation) {
        if (!body_copy.empty() &&
            !send_all(existing_sock, reinterpret_cast<const char*>(body_copy.data()), body_copy.size())) {
            auto& st = http_state();
            std::lock_guard<std::mutex> lock(st.mu);
            if (transId < MLB_HTTP_MAX_TRANSACTIONS && st.trans[transId].in_use) {
                st.trans[transId].close_socket();
            }
            if (sent_ea) vm_write32(sent_ea, 0u);
            return MLB_HTTP_ERR_SEND_FAILED;
        }
        {
            auto& st = http_state();
            std::lock_guard<std::mutex> lock(st.mu);
            if (transId < MLB_HTTP_MAX_TRANSACTIONS && st.trans[transId].in_use) {
                st.trans[transId].req_bytes_sent += size;
            }
        }
        if (sent_ea) vm_write32(sent_ea, size);
        return MLB_CELL_OK;
    }

    char port_str[16];
    std::snprintf(port_str, sizeof(port_str), "%u", static_cast<unsigned>(target_port));

    struct addrinfo hints{};
    hints.ai_family   = AF_UNSPEC;
    hints.ai_socktype = SOCK_STREAM;
    hints.ai_protocol = IPPROTO_TCP;

    struct addrinfo* res = nullptr;
    if (getaddrinfo(target_host.c_str(), port_str, &hints, &res) != 0 || !res) {
        if (res) freeaddrinfo(res);
        if (sent_ea) vm_write32(sent_ea, 0u);
        std::printf("[mlb16_online] getaddrinfo failed for %s:%s\n", target_host.c_str(), port_str);
        return MLB_HTTP_ERR_CONN_FAILED;
    }

    mlb_sock_t sock = socket(res->ai_family, res->ai_socktype, res->ai_protocol);
    if (sock == MLB_INVALID_SOCK) {
        freeaddrinfo(res);
        if (sent_ea) vm_write32(sent_ea, 0u);
        return MLB_HTTP_ERR_CONN_FAILED;
    }

    apply_sock_timeout(sock, true, send_to_us);
    apply_sock_timeout(sock, false, recv_to_us);

    if (connect(sock, res->ai_addr, static_cast<int>(res->ai_addrlen)) != 0) {
        mlb_close_sock(sock);
        freeaddrinfo(res);
        if (sent_ea) vm_write32(sent_ea, 0u);
        std::printf("[mlb16_online] connect failed to %s:%s (is server/server.py running?)\n",
                    target_host.c_str(), port_str);
        return MLB_HTTP_ERR_CONN_FAILED;
    }
    freeaddrinfo(res);

    if (!send_all(sock, req_head.data(), req_head.size()) ||
        (!body_copy.empty() && !send_all(sock, reinterpret_cast<const char*>(body_copy.data()), body_copy.size()))) {
        mlb_close_sock(sock);
        if (sent_ea) vm_write32(sent_ea, 0u);
        return MLB_HTTP_ERR_SEND_FAILED;
    }

    const u32 bytes_sent_now = defer_initial_body ? 0u : size;
    {
        auto& st = http_state();
        std::lock_guard<std::mutex> lock(st.mu);
        if (transId < MLB_HTTP_MAX_TRANSACTIONS && st.trans[transId].in_use) {
            st.trans[transId].sock = sock;
            st.trans[transId].req_headers_sent = true;
            st.trans[transId].req_bytes_sent = bytes_sent_now;
        } else {
            mlb_close_sock(sock);
            return MLB_HTTP_ERR_NOT_FOUND;
        }
    }

    if (sent_ea) vm_write32(sent_ea, bytes_sent_now);
    return MLB_CELL_OK;
}

s32 mlb_cellHttpRecvResponse(u32 transId, void* buf_ptr, u32 size, void* recv_ptr) {
    u32 buf_ea  = to_ea(buf_ptr);
    u32 recv_ea = to_ea(recv_ptr);

    auto& st = http_state();
    std::lock_guard<std::mutex> lock(st.mu);
    if (!st.initialized) return MLB_HTTP_ERR_NOT_INIT;
    if (transId >= MLB_HTTP_MAX_TRANSACTIONS || !st.trans[transId].in_use) return MLB_HTTP_ERR_NOT_FOUND;
    HttpTrans& t = st.trans[transId];

    const s32 herr = ensure_headers_read_locked(t);
    if (herr != MLB_CELL_OK) {
        if (recv_ea) vm_write32(recv_ea, 0u);
        return herr;
    }

    if (!buf_ea || size == 0) {
        if (recv_ea) vm_write32(recv_ea, 0u);
        return MLB_CELL_OK;
    }
    if ((t.content_length_known && t.body_received >= t.content_length) || t.eof_reached) {
        if (recv_ea) vm_write32(recv_ea, 0u);
        return MLB_CELL_OK;
    }

    u32 filled = 0;
    if (t.body_overflow_pos < t.body_overflow.size()) {
        const size_t avail = t.body_overflow.size() - t.body_overflow_pos;
        const u32 copy = static_cast<u32>(std::min<size_t>(avail, size));
        vm_note_host_write(vm_base + buf_ea, copy);
        std::memcpy(vm_base + buf_ea, t.body_overflow.data() + t.body_overflow_pos, copy);
        t.body_overflow_pos += copy;
        filled += copy;
        t.body_received += copy;
    }

    while (filled < size) {
        u32 want = size - filled;
        if (t.content_length_known) {
            const u64 rem = t.content_length - t.body_received;
            if (rem == 0) break;
            if (want > rem) want = static_cast<u32>(rem);
        }
        vm_note_host_write(vm_base + buf_ea + filled, want);
        int n = recv(t.sock, reinterpret_cast<char*>(vm_base + buf_ea + filled), static_cast<int>(want), 0);
        if (n < 0) {
            if (filled > 0) break;
            if (recv_ea) vm_write32(recv_ea, 0u);
            return MLB_HTTP_ERR_RECV_FAILED;
        }
        if (n == 0) {
            t.eof_reached = true;
            if (!t.content_length_known) {
                t.content_length = t.body_received;
                t.content_length_known = true;
            }
            break;
        }
        filled += static_cast<u32>(n);
        t.body_received += static_cast<u32>(n);
    }

    if (recv_ea) vm_write32(recv_ea, filled);
    return MLB_CELL_OK;
}

s32 mlb_cellHttpResponseGetStatusCode(u32 transId, void* code_ptr) {
    u32 code_ea = to_ea(code_ptr);
    if (!code_ea) return MLB_HTTP_ERR_INVALID_PARAM;
    auto& st = http_state();
    std::lock_guard<std::mutex> lock(st.mu);
    if (!st.initialized) return MLB_HTTP_ERR_NOT_INIT;
    if (transId >= MLB_HTTP_MAX_TRANSACTIONS || !st.trans[transId].in_use) return MLB_HTTP_ERR_NOT_FOUND;
    const s32 herr = ensure_headers_read_locked(st.trans[transId]);
    if (herr != MLB_CELL_OK) return herr;
    vm_write32(code_ea, static_cast<u32>(st.trans[transId].status_code));
    return MLB_CELL_OK;
}

s32 mlb_cellHttpResponseGetContentLength(u32 transId, void* len_ptr) {
    u32 len_ea = to_ea(len_ptr);
    if (!len_ea) return MLB_HTTP_ERR_INVALID_PARAM;
    auto& st = http_state();
    std::lock_guard<std::mutex> lock(st.mu);
    if (!st.initialized) return MLB_HTTP_ERR_NOT_INIT;
    if (transId >= MLB_HTTP_MAX_TRANSACTIONS || !st.trans[transId].in_use) return MLB_HTTP_ERR_NOT_FOUND;
    const s32 herr = ensure_headers_read_locked(st.trans[transId]);
    if (herr != MLB_CELL_OK) return herr;
    if (!st.trans[transId].content_length_known) return MLB_HTTP_ERR_NO_CONTENT_LEN;
    vm_write64(len_ea, st.trans[transId].content_length);
    return MLB_CELL_OK;
}

s32 mlb_cellHttpResponseGetHeader(u32 transId, void* header_ptr, const void* name_ptr,
                                  void* pool_ptr, u32 poolSize, void* req_ptr) {
    auto& st = http_state();
    std::lock_guard<std::mutex> lock(st.mu);
    if (!st.initialized) return MLB_HTTP_ERR_NOT_INIT;
    if (transId >= MLB_HTTP_MAX_TRANSACTIONS || !st.trans[transId].in_use) return MLB_HTTP_ERR_NOT_FOUND;
    const s32 herr = ensure_headers_read_locked(st.trans[transId]);
    if (herr != MLB_CELL_OK) return herr;
    return lookup_header_to_guest(st.trans[transId].resp_headers,
                                  to_ea(header_ptr), to_ea(name_ptr),
                                  to_ea(pool_ptr), poolSize, to_ea(req_ptr));
}

} // namespace

extern "C" int mlb16_online_is_enabled(void) {
    return env_truthy("MLB16_LOCAL_SERVER") ? 1 : 0;
}

extern "C" void mlb16_online_register_hle(void) {
    if (!mlb16_online_is_enabled()) {
        return;
    }

    std::printf("[mlb16_online] Local online server mode ENABLED (target=%s:%u, online_id=\"%s\")\n",
                server_host().c_str(), static_cast<unsigned>(server_port()), online_id().c_str());

    // cellNetCtl
    ps3_hle_register(0x8B3EBA69u, "cellNetCtlGetState",                  (void*)mlb_cellNetCtlGetState);
    ps3_hle_register(0x04459230u, "cellNetCtlNetStartDialogLoadAsync",   (void*)mlb_cellNetCtlNetStartDialogLoadAsync);
    ps3_hle_register(0x0F1F13D3u, "cellNetCtlNetStartDialogUnloadAsync", (void*)mlb_cellNetCtlNetStartDialogUnloadAsync);

    // sceNp (manager + local ticket + safe basic/lookup/signaling)
    ps3_hle_register(0xA7BFF757u, "sceNpManagerGetStatus",                (void*)mlb_sceNpManagerGetStatus);
    ps3_hle_register(0xE7DCD3B4u, "sceNpManagerRegisterCallback",         (void*)mlb_sceNpManagerRegisterCallback);
    ps3_hle_register(0x52A6B523u, "sceNpManagerUnregisterCallback",       (void*)mlb_sceNpManagerUnregisterCallback);
    ps3_hle_register(0xFE37A7F4u, "sceNpManagerGetNpId",                  (void*)mlb_sceNpManagerGetNpId);
    ps3_hle_register(0x8297F1ECu, "sceNpManagerRequestTicket2",           (void*)mlb_sceNpManagerRequestTicket2);
    ps3_hle_register(0x0968AA36u, "sceNpManagerGetTicket",                (void*)mlb_sceNpManagerGetTicket);
    ps3_hle_register(0xBDC07FD5u, "sceNpManagerGetNetworkTime",           (void*)mlb_sceNpManagerGetNetworkTime);
    ps3_hle_register(0xB66D1C46u, "sceNpManagerGetEntitlementIdList",     (void*)mlb_sceNpManagerGetEntitlementIdList);
    ps3_hle_register(0x6EE62ED2u, "sceNpManagerGetContentRatingFlag",     (void*)mlb_sceNpManagerGetContentRatingFlag);
    ps3_hle_register(0xEB7A3D84u, "sceNpManagerGetChatRestrictionFlag",   (void*)mlb_sceNpManagerGetChatRestrictionFlag);

    ps3_hle_register(0x01FBBC9Bu, "sceNpBasicSendMessageGui",                   (void*)mlb_np_ok);
    ps3_hle_register(0x168A3117u, "sceNpBasicAddPlayersHistory",                (void*)mlb_np_ok);
    ps3_hle_register(0x1FDB3EC2u, "sceNpLookupUserProfileWithAvatarSizeAsync",  (void*)mlb_np_ok);
    ps3_hle_register(0x260CAEDDu, "sceNpBasicGetFriendPresenceByNpId2",         (void*)mlb_np_not_found);
    ps3_hle_register(0x27C69EBAu, "sceNpBasicAddFriend",                        (void*)mlb_np_ok);
    ps3_hle_register(0x5E849303u, "sceNpBasicSetPresenceDetails2",              (void*)mlb_np_ok);
    ps3_hle_register(0x6453B27Bu, "sceNpBasicGetFriendPresenceByIndex2",        (void*)mlb_np_not_found);
    ps3_hle_register(0x64A704CCu, "sceNpBasicRecvMessageAttachmentLoad",        (void*)mlb_np_not_found);
    ps3_hle_register(0x95C7BBA3u, "sceNpSignalingTerminateConnection",          (void*)mlb_np_ok);
    ps3_hle_register(0xBAB91FC9u, "sceNpBasicGetPlayersHistoryEntry",           (void*)mlb_np_not_found);
    ps3_hle_register(0xD12E40AEu, "sceNpLookupNpIdAsync",                       (void*)mlb_np_ok);
    ps3_hle_register(0xF2B3338Au, "sceNpBasicGetBlockListEntry",                (void*)mlb_np_not_found);

    // cellSsl & cellHttps
    ps3_hle_register(0xFB02C9D2u, "cellSslInit",              (void*)mlb_ssl_ok);
    ps3_hle_register(0x1650AEA4u, "cellSslEnd",               (void*)mlb_ssl_ok);
    ps3_hle_register(0x571AFACAu, "cellSslCertificateLoader", (void*)mlb_cellSslCertificateLoader);
    ps3_hle_register(0x522180BCu, "cellHttpsInit",            (void*)mlb_ssl_ok);

    // cellHttpUtil
    ps3_hle_register(0x32FAAF58u, "cellHttpUtilParseUri",      (void*)mlb_cellHttpUtilParseUri);
    ps3_hle_register(0x83FAA354u, "cellHttpUtilBase64Encoder", (void*)mlb_cellHttpUtilBase64Encoder);

    // cellHttp core
    ps3_hle_register(0x250C386Cu, "cellHttpInit",                     (void*)mlb_cellHttpInit);
    ps3_hle_register(0xD276FF1Fu, "cellHttpEnd",                      (void*)mlb_cellHttpEnd);
    ps3_hle_register(0x9638F766u, "cellHttpInitCookie",               (void*)mlb_ssl_ok);
    ps3_hle_register(0x61B2BADEu, "cellHttpEndCookie",                (void*)mlb_ssl_ok);
    ps3_hle_register(0x4E4EE53Au, "cellHttpCreateClient",             (void*)mlb_cellHttpCreateClient);
    ps3_hle_register(0x980855ACu, "cellHttpDestroyClient",            (void*)mlb_cellHttpDestroyClient);
    ps3_hle_register(0x2033B878u, "cellHttpClientCloseAllConnections",(void*)mlb_cellHttpClientCloseAllConnections);
    ps3_hle_register(0x052A80D9u, "cellHttpCreateTransaction",        (void*)mlb_cellHttpCreateTransaction);
    ps3_hle_register(0x32F5CAE2u, "cellHttpDestroyTransaction",       (void*)mlb_cellHttpDestroyTransaction);
    ps3_hle_register(0xED993147u, "cellHttpRequestAddHeader",         (void*)mlb_cellHttpRequestAddHeader);
    ps3_hle_register(0x0B9FEA5Fu, "cellHttpRequestGetHeader",         (void*)mlb_cellHttpRequestGetHeader);
    ps3_hle_register(0xAF73A64Eu, "cellHttpRequestSetContentLength",  (void*)mlb_cellHttpRequestSetContentLength);
    ps3_hle_register(0xA755B005u, "cellHttpSendRequest",              (void*)mlb_cellHttpSendRequest);
    ps3_hle_register(0x61C90691u, "cellHttpRecvResponse",             (void*)mlb_cellHttpRecvResponse);
    ps3_hle_register(0x10D0D7FCu, "cellHttpResponseGetStatusCode",    (void*)mlb_cellHttpResponseGetStatusCode);
    ps3_hle_register(0x464FF889u, "cellHttpResponseGetContentLength", (void*)mlb_cellHttpResponseGetContentLength);
    ps3_hle_register(0x4F5D8D20u, "cellHttpResponseGetHeader",        (void*)mlb_cellHttpResponseGetHeader);

    // cellHttpClient options
    ps3_hle_register(0x1395D8D1u, "cellHttpClientSetSslCallback",                  (void*)mlb_cellHttpClientSetOk);
    ps3_hle_register(0x473CD9F1u, "cellHttpClientSetRedirectCallback",             (void*)mlb_cellHttpClientSetOk);
    ps3_hle_register(0x660D42A9u, "cellHttpClientSetAuthenticationCallback",       (void*)mlb_cellHttpClientSetOk);
    ps3_hle_register(0xB6FEB84Bu, "cellHttpClientSetTransactionStateCallback",     (void*)mlb_cellHttpClientSetOk);
    ps3_hle_register(0x224E1610u, "cellHttpClientSetRecvTimeout",                  (void*)mlb_cellHttpClientSetRecvTimeout);
    ps3_hle_register(0x71714CDCu, "cellHttpClientSetSendTimeout",                  (void*)mlb_cellHttpClientSetSendTimeout);
    ps3_hle_register(0xD7471088u, "cellHttpClientSetConnTimeout",                  (void*)mlb_cellHttpClientSetConnTimeout);
    ps3_hle_register(0x434419C8u, "cellHttpClientSetCookieStatus",                 (void*)mlb_cellHttpClientSetCookieStatus);
    ps3_hle_register(0xEB9C1E5Eu, "cellHttpClientGetCookieStatus",                 (void*)mlb_cellHttpClientGetCookieStatus);
    ps3_hle_register(0x211D8BA3u, "cellHttpClientSetAutoRedirect",                 (void*)mlb_cellHttpClientSetAutoRedirect);
    ps3_hle_register(0x2960E309u, "cellHttpClientGetAutoRedirect",                 (void*)mlb_cellHttpClientGetAutoRedirect);
    ps3_hle_register(0x5D473170u, "cellHttpClientSetKeepAlive",                    (void*)mlb_cellHttpClientSetKeepAlive);
    ps3_hle_register(0x591C21A8u, "cellHttpClientGetKeepAlive",                    (void*)mlb_cellHttpClientGetKeepAlive);
    ps3_hle_register(0x296A46CFu, "cellHttpClientSetPipeline",                     (void*)mlb_cellHttpClientSetPipeline);
    ps3_hle_register(0x2A1F28F6u, "cellHttpClientGetPipeline",                     (void*)mlb_cellHttpClientGetPipeline);
    ps3_hle_register(0x40547D8Bu, "cellHttpClientSetVersion",                      (void*)mlb_cellHttpClientSetVersion);
    ps3_hle_register(0xDC405507u, "cellHttpClientGetVersion",                      (void*)mlb_cellHttpClientGetVersion);
    ps3_hle_register(0xCAC9FC34u, "cellHttpClientSetUserAgent",                    (void*)mlb_cellHttpClientSetUserAgent);
    ps3_hle_register(0xEE05B0C1u, "cellHttpClientGetUserAgent",                    (void*)mlb_cellHttpClientGetUserAgent);
    ps3_hle_register(0x8EAF47A3u, "cellHttpClientSetAutoAuthentication",           (void*)mlb_cellHttpClientSetAutoAuthentication);
    ps3_hle_register(0x5980A293u, "cellHttpClientGetAutoAuthentication",           (void*)mlb_cellHttpClientGetAutoAuthentication);
    ps3_hle_register(0x6EED4999u, "cellHttpClientSetAuthenticationCacheStatus",    (void*)mlb_cellHttpClientSetAuthenticationCacheStatus);
    ps3_hle_register(0xFCE39343u, "cellHttpClientGetAuthenticationCacheStatus",    (void*)mlb_cellHttpClientGetAuthenticationCacheStatus);
    ps3_hle_register(0xD7D3CD5Du, "cellHttpClientSetProxy",                        (void*)mlb_cellHttpClientSetOk);
    ps3_hle_register(0x4D40CF98u, "cellHttpClientGetProxy",                        (void*)mlb_cellHttpClientGetProxy);
    ps3_hle_register(0x8AA5FCD3u, "cellHttpClientSetTotalPoolSize",                (void*)mlb_cellHttpClientSetOk);
    ps3_hle_register(0xBF6E3659u, "cellHttpClientSetRecvBufferSize",               (void*)mlb_cellHttpClientSetOk);
    ps3_hle_register(0x6884CDB7u, "cellHttp_6884CDB7",                             (void*)mlb_cellHttpClientSetOk);
    ps3_hle_register(0xADD66B5Cu, "cellHttp_ADD66B5C",                             (void*)mlb_cellHttpClientSetOk);
    ps3_hle_register(0xAD6A2E5Bu, "cellHttp_AD6A2E5B",                             (void*)mlb_cellHttpClientSetOk);
    ps3_hle_register(0xA1709ABDu, "sceNpManagerGetEntitlementById",                (void*)mlb_np_not_found);
}


#ifdef _WIN32
namespace {

HANDLE g_owned_server_proc = nullptr;
std::once_flag g_server_atexit_once;

bool win_file_exists(const std::wstring& p) {
    DWORD a = GetFileAttributesW(p.c_str());
    return a != INVALID_FILE_ATTRIBUTES && !(a & FILE_ATTRIBUTE_DIRECTORY);
}

bool win_dir_exists(const std::wstring& p) {
    DWORD a = GetFileAttributesW(p.c_str());
    return a != INVALID_FILE_ATTRIBUTES && (a & FILE_ATTRIBUTE_DIRECTORY);
}

std::wstring win_join(const std::wstring& a, const std::wstring& b) {
    if (a.empty()) return b;
    wchar_t c = a.back();
    return (c == L'\\' || c == L'/') ? a + b : a + L"\\" + b;
}

std::wstring win_dir_of(const std::wstring& p) {
    size_t i = p.find_last_of(L"\\/");
    return (i == std::wstring::npos) ? L"" : p.substr(0, i);
}

std::wstring win_absolute(const std::wstring& p) {
    wchar_t buf[MAX_PATH * 4];
    DWORD n = GetFullPathNameW(p.c_str(), static_cast<DWORD>(sizeof(buf) / sizeof(buf[0])), buf, nullptr);
    return (n > 0 && n < sizeof(buf) / sizeof(buf[0])) ? std::wstring(buf) : p;
}

void win_ensure_dir_recursive(const std::wstring& dir) {
    if (dir.empty()) return;
    std::wstring tmp = dir;
    size_t start = 0;
    if (tmp.size() >= 2 && tmp[1] == L':') start = 2;
    while (start < tmp.size() && (tmp[start] == L'\\' || tmp[start] == L'/')) ++start;
    for (size_t i = start; i < tmp.size(); ++i) {
        if (tmp[i] == L'\\' || tmp[i] == L'/') {
            wchar_t saved = tmp[i];
            tmp[i] = L'\0';
            CreateDirectoryW(tmp.c_str(), nullptr);
            tmp[i] = saved;
        }
    }
    CreateDirectoryW(tmp.c_str(), nullptr);
}

std::wstring ansi_to_wide(const char* s) {
    if (!s || !*s) return {};
    int n = MultiByteToWideChar(CP_ACP, 0, s, -1, nullptr, 0);
    if (n <= 1) return {};
    std::wstring w(static_cast<size_t>(n - 1), L'\0');
    MultiByteToWideChar(CP_ACP, 0, s, -1, &w[0], n);
    return w;
}

std::string wide_to_utf8(const std::wstring& w) {
    if (w.empty()) return {};
    int n = WideCharToMultiByte(CP_UTF8, 0, w.data(), static_cast<int>(w.size()), nullptr, 0, nullptr, nullptr);
    if (n <= 0) return {};
    std::string s(static_cast<size_t>(n), '\0');
    WideCharToMultiByte(CP_UTF8, 0, w.data(), static_cast<int>(w.size()), &s[0], n, nullptr, nullptr);
    return s;
}

bool is_local_server_listening(u16 port) {
    SOCKET s = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (s == INVALID_SOCKET) return false;
    u_long nonblock = 1;
    ioctlsocket(s, FIONBIO, &nonblock);
    sockaddr_in addr{};
    addr.sin_family = AF_INET;
    addr.sin_port = htons(port);
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    int r = connect(s, reinterpret_cast<sockaddr*>(&addr), sizeof(addr));
    bool ok = false;
    if (r == 0) {
        ok = true;
    } else if (WSAGetLastError() == WSAEWOULDBLOCK) {
        fd_set wfds;
        FD_ZERO(&wfds);
        FD_SET(s, &wfds);
        timeval tv{0, 150000};
        if (select(0, nullptr, &wfds, nullptr, &tv) > 0) {
            int err = 0;
            int len = sizeof(err);
            if (getsockopt(s, SOL_SOCKET, SO_ERROR, reinterpret_cast<char*>(&err), &len) == 0 && err == 0)
                ok = true;
        }
    }
    closesocket(s);
    return ok;
}

void notify_server_watch_pid(u16 port, DWORD pid) {
    SOCKET s = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (s == INVALID_SOCKET) return;
    DWORD timeout_ms = 500;
    setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, reinterpret_cast<const char*>(&timeout_ms), sizeof(timeout_ms));
    setsockopt(s, SOL_SOCKET, SO_SNDTIMEO, reinterpret_cast<const char*>(&timeout_ms), sizeof(timeout_ms));
    sockaddr_in addr{};
    addr.sin_family = AF_INET;
    addr.sin_port = htons(port);
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (connect(s, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) == 0) {
        std::string req = "GET /_watch_pid?pid=" + std::to_string(pid) +
                          " HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n";
        send(s, req.data(), static_cast<int>(req.size()), 0);
        char buf[128];
        while (recv(s, buf, sizeof(buf), 0) > 0) {}
    }
    closesocket(s);
}

void stop_owned_server() {
    if (!g_owned_server_proc) return;
    if (WaitForSingleObject(g_owned_server_proc, 0) == WAIT_TIMEOUT) {
        TerminateProcess(g_owned_server_proc, 0);
        WaitForSingleObject(g_owned_server_proc, 1000);
    }
    CloseHandle(g_owned_server_proc);
    g_owned_server_proc = nullptr;
}

bool probe_python_runner(const std::wstring& exe, const std::wstring& extra_args) {
    SECURITY_ATTRIBUTES sa{sizeof(sa), nullptr, TRUE};
    HANDLE nul = CreateFileW(L"NUL", GENERIC_READ | GENERIC_WRITE,
                             FILE_SHARE_READ | FILE_SHARE_WRITE, &sa, OPEN_EXISTING, 0, nullptr);
    if (nul == INVALID_HANDLE_VALUE) return false;
    std::wstring cmd = L"\"" + exe + L"\"";
    if (!extra_args.empty()) cmd += L" " + extra_args;
    cmd += L" --version";
    std::vector<wchar_t> buf(cmd.begin(), cmd.end());
    buf.push_back(L'\0');
    STARTUPINFOW si{};
    si.cb = sizeof(si);
    si.dwFlags = STARTF_USESTDHANDLES;
    si.hStdInput = nul;
    si.hStdOutput = nul;
    si.hStdError = nul;
    PROCESS_INFORMATION pi{};
    BOOL ok = CreateProcessW(nullptr, buf.data(), nullptr, nullptr, TRUE, CREATE_NO_WINDOW,
                             nullptr, nullptr, &si, &pi);
    CloseHandle(nul);
    if (!ok) return false;
    CloseHandle(pi.hThread);
    DWORD wait = WaitForSingleObject(pi.hProcess, 2000);
    DWORD code = 1;
    if (wait == WAIT_OBJECT_0) {
        GetExitCodeProcess(pi.hProcess, &code);
    } else {
        TerminateProcess(pi.hProcess, 1);
    }
    CloseHandle(pi.hProcess);
    return (wait == WAIT_OBJECT_0 && code == 0);
}

struct WsaGuard {
    bool active = false;
    WsaGuard() {
        WSADATA wsa{};
        active = (WSAStartup(MAKEWORD(2, 2), &wsa) == 0);
    }
    ~WsaGuard() {
        if (active) WSACleanup();
    }
};

} // namespace
#endif // _WIN32

extern "C" void mlb16_online_ensure_local_server(const char* data_dir) {
#ifdef _WIN32
    if (!mlb16_online_is_enabled()) return;

    const std::string host = server_host();
    if (!iequals(host, "127.0.0.1") && !iequals(host, "localhost")) return;

    const u16 port = server_port();
    WsaGuard wsa;
    if (!wsa.active) {
        std::printf("[mlb16_online] WARNING: WSAStartup failed; continuing in offline mode.\n");
        _putenv_s("MLB16_LOCAL_SERVER", "");
        _putenv_s("PS3_NET_ONLINE", "");
        return;
    }

    if (is_local_server_listening(port)) {
        std::printf("[mlb16_online] Local server already listening on 127.0.0.1:%u\n",
                    static_cast<unsigned>(port));
        return;
    }

    wchar_t exe_buf[MAX_PATH * 2]{};
    DWORD exe_len = GetModuleFileNameW(nullptr, exe_buf, static_cast<DWORD>(sizeof(exe_buf) / sizeof(exe_buf[0])));
    std::wstring exe_dir = (exe_len > 0) ? win_dir_of(std::wstring(exe_buf, exe_len)) : L"";

    wchar_t cwd_buf[MAX_PATH * 2]{};
    DWORD cwd_len = GetCurrentDirectoryW(static_cast<DWORD>(sizeof(cwd_buf) / sizeof(cwd_buf[0])), cwd_buf);
    std::wstring cwd_dir = (cwd_len > 0) ? std::wstring(cwd_buf, cwd_len) : L"";

    std::wstring server_dir;
    const std::wstring dir_cands[] = {
        win_join(exe_dir, L"server"),
        win_join(win_dir_of(exe_dir), L"server"),
        win_join(cwd_dir, L"server"),
    };
    for (const auto& d : dir_cands) {
        if (!d.empty() && (win_file_exists(win_join(d, L"server.py")) ||
                           win_file_exists(win_join(d, L"mlb16_server.exe")))) {
            server_dir = win_absolute(d);
            break;
        }
    }

    std::wstring runner;
    std::wstring runner_args;
    bool runner_is_exe = false;

    const std::wstring exe_cands[] = {
        server_dir.empty() ? L"" : win_join(server_dir, L"mlb16_server.exe"),
        exe_dir.empty() ? L"" : win_join(exe_dir, L"mlb16_server.exe"),
    };
    for (const auto& e : exe_cands) {
        if (!e.empty() && win_file_exists(e)) {
            runner = win_absolute(e);
            runner_is_exe = true;
            break;
        }
    }

    if (runner.empty() && !server_dir.empty() && win_file_exists(win_join(server_dir, L"server.py"))) {
        std::wstring bundled_py = win_join(server_dir, L"python\\python.exe");
        if (win_file_exists(bundled_py)) {
            runner = win_absolute(bundled_py);
        } else {
            wchar_t found[MAX_PATH * 2]{};
            constexpr DWORD found_cap = static_cast<DWORD>(sizeof(found) / sizeof(found[0]));
            if (SearchPathW(nullptr, L"python.exe", nullptr, found_cap, found, nullptr) &&
                probe_python_runner(found, L"")) {
                runner = found;
            } else if (SearchPathW(nullptr, L"python3.exe", nullptr, found_cap, found, nullptr) &&
                       probe_python_runner(found, L"")) {
                runner = found;
            } else if (SearchPathW(nullptr, L"py.exe", nullptr, found_cap, found, nullptr) &&
                       probe_python_runner(found, L"-3")) {
                runner = found;
                runner_args = L"-3";
            }
        }
    }

    if (runner.empty()) {
        std::printf("[mlb16_online] WARNING: Local online server runtime not found (missing server/ or Python 3); continuing in offline mode.\n");
        _putenv_s("MLB16_LOCAL_SERVER", "");
        _putenv_s("PS3_NET_ONLINE", "");
        return;
    }

    // Prefer wide RECOMPLAUNCHER_DATA env when it matches or when data_dir is unset;
    // otherwise convert data_dir so --data=... overrides RECOMPLAUNCHER_DATA cleanly.
    std::wstring wdata_dir;
    const wchar_t* env_rl_data = _wgetenv(L"RECOMPLAUNCHER_DATA");
    if (data_dir && *data_dir) {
        std::wstring arg_w = ansi_to_wide(data_dir);
        if (env_rl_data && *env_rl_data && wide_to_utf8(env_rl_data) == wide_to_utf8(arg_w)) {
            wdata_dir = env_rl_data;
        } else {
            wdata_dir = arg_w;
        }
    } else if (env_rl_data && *env_rl_data) {
        wdata_dir = env_rl_data;
    }

    std::wstring profile_dir;
    std::wstring content_dir;
    std::wstring server_log_path;
    if (!wdata_dir.empty()) {
        std::wstring base_srv_data = win_join(win_absolute(wdata_dir), L"server");
        profile_dir = win_join(base_srv_data, L"profiles");
        content_dir = win_join(base_srv_data, L"content");
        server_log_path = win_join(base_srv_data, L"server.log");
        win_ensure_dir_recursive(base_srv_data);
    } else {
        std::wstring base_srv = !server_dir.empty() ? server_dir : exe_dir;
        profile_dir = win_join(base_srv, L"profiles");
        content_dir = win_join(base_srv, L"content");
        server_log_path = win_join(base_srv, L"server.log");
    }
    win_ensure_dir_recursive(profile_dir);
    win_ensure_dir_recursive(content_dir);

    std::wstring work_dir = !server_dir.empty() ? win_dir_of(server_dir) : exe_dir;
    if (work_dir.empty()) work_dir = server_dir;

    SECURITY_ATTRIBUTES sa{sizeof(sa), nullptr, TRUE};
    HANDLE log = CreateFileW(server_log_path.c_str(), GENERIC_WRITE,
                             FILE_SHARE_READ | FILE_SHARE_WRITE, &sa,
                             CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
    HANDLE nul = CreateFileW(L"NUL", GENERIC_READ,
                             FILE_SHARE_READ | FILE_SHARE_WRITE, &sa,
                             OPEN_EXISTING, 0, nullptr);
    HANDLE std_out = (log != INVALID_HANDLE_VALUE) ? log : nul;

    // First-run disc asset extraction (non-fatal if it fails).
    if (!runner_is_exe && !server_dir.empty()) {
        std::wstring extract_py = win_join(server_dir, L"extract_disc_assets.py");
        bool need_extract = !win_file_exists(win_join(content_dir, L"live_roster.zip")) ||
                            !win_file_exists(win_join(content_dir, L"item_data_client.xml"));
        if (need_extract && win_file_exists(extract_py)) {
            const wchar_t* iso_env = _wgetenv(L"PS3_ISO_PATH");
            const wchar_t* dkey_env = _wgetenv(L"PS3_ISO_DKEY");
            const wchar_t* vfs_env = _wgetenv(L"PS3_VFS_ROOT");
            std::wstring src_args;
            if (iso_env && *iso_env && win_file_exists(iso_env)) {
                src_args = L" --iso \"" + win_absolute(iso_env) + L"\"";
                if (dkey_env && *dkey_env) {
                    src_args += L" --dkey \"" + std::wstring(dkey_env) + L"\"";
                }
            } else if (vfs_env && *vfs_env && win_dir_exists(vfs_env)) {
                std::wstring vfs_abs = win_absolute(vfs_env);
                if (win_file_exists(win_join(vfs_abs, L"PS3_GAME\\USRDIR\\MLBPS3_GD.WAD")) ||
                    win_file_exists(win_join(vfs_abs, L"MLBPS3_GD.WAD"))) {
                    src_args = L" --dump \"" + vfs_abs + L"\"";
                }
            }
            if (!src_args.empty()) {
                std::wstring ecmd = L"\"" + runner + L"\"";
                if (!runner_args.empty()) ecmd += L" " + runner_args;
                ecmd += L" -B \"" + extract_py + L"\" --out \"" + content_dir + L"\"" + src_args;
                std::vector<wchar_t> ebuf(ecmd.begin(), ecmd.end());
                ebuf.push_back(L'\0');
                STARTUPINFOW esi{};
                esi.cb = sizeof(esi);
                esi.dwFlags = STARTF_USESTDHANDLES;
                esi.hStdInput = nul;
                esi.hStdOutput = std_out;
                esi.hStdError = std_out;
                PROCESS_INFORMATION epi{};
                if (CreateProcessW(nullptr, ebuf.data(), nullptr, nullptr, TRUE, CREATE_NO_WINDOW,
                                   nullptr, work_dir.empty() ? nullptr : work_dir.c_str(), &esi, &epi)) {
                    WaitForSingleObject(epi.hProcess, 30000);
                    CloseHandle(epi.hThread);
                    CloseHandle(epi.hProcess);
                }
            }
        }
    }

    std::wstring scmd = L"\"" + runner + L"\"";
    if (!runner_is_exe) {
        if (!runner_args.empty()) scmd += L" " + runner_args;
        scmd += L" -B \"" + win_join(server_dir, L"server.py") + L"\"";
    }
    scmd += L" --port " + std::to_wstring(port) +
            L" --profile player" +
            L" --profile-dir \"" + profile_dir + L"\"" +
            L" --roster-source \"" + content_dir + L"\"";
    std::wstring services_xml = win_join(content_dir, L"services.xml");
    if (win_file_exists(services_xml)) {
        scmd += L" --services-xml \"" + services_xml + L"\"";
    }
    const wchar_t* online_id_env = _wgetenv(L"PS3_NP_ONLINE_ID");
    if (online_id_env && *online_id_env) {
        scmd += L" --online-id \"" + std::wstring(online_id_env) + L"\"";
    }
    scmd += L" --allow-watch-pid";

    std::vector<wchar_t> sbuf(scmd.begin(), scmd.end());
    sbuf.push_back(L'\0');
    STARTUPINFOW ssi{};
    ssi.cb = sizeof(ssi);
    ssi.dwFlags = STARTF_USESTDHANDLES;
    ssi.hStdInput = nul;
    ssi.hStdOutput = std_out;
    ssi.hStdError = std_out;
    PROCESS_INFORMATION spi{};
    BOOL started = CreateProcessW(nullptr, sbuf.data(), nullptr, nullptr, TRUE, CREATE_NO_WINDOW,
                                  nullptr, work_dir.empty() ? nullptr : work_dir.c_str(), &ssi, &spi);
    if (log != INVALID_HANDLE_VALUE) CloseHandle(log);
    if (nul != INVALID_HANDLE_VALUE) CloseHandle(nul);

    if (!started) {
        std::printf("[mlb16_online] WARNING: Failed to spawn local server on 127.0.0.1:%u; continuing in offline mode.\n",
                    static_cast<unsigned>(port));
        _putenv_s("MLB16_LOCAL_SERVER", "");
        _putenv_s("PS3_NET_ONLINE", "");
        return;
    }

    CloseHandle(spi.hThread);
    bool listening = false;
    for (int i = 0; i < 40; ++i) {
        if (is_local_server_listening(port)) {
            listening = true;
            break;
        }
        if (WaitForSingleObject(spi.hProcess, 0) != WAIT_TIMEOUT) break;
        Sleep(100);
    }

    if (listening) {
        g_owned_server_proc = spi.hProcess;
        std::call_once(g_server_atexit_once, []() { std::atexit(stop_owned_server); });
        notify_server_watch_pid(port, GetCurrentProcessId());
        std::printf("[mlb16_online] Auto-started local server on 127.0.0.1:%u\n",
                    static_cast<unsigned>(port));
        return;
    }

    if (WaitForSingleObject(spi.hProcess, 0) == WAIT_TIMEOUT) {
        TerminateProcess(spi.hProcess, 0);
        WaitForSingleObject(spi.hProcess, 1000);
    }
    CloseHandle(spi.hProcess);
    std::printf("[mlb16_online] WARNING: Failed to start local server on 127.0.0.1:%u; continuing in offline mode.\n",
                static_cast<unsigned>(port));
    _putenv_s("MLB16_LOCAL_SERVER", "");
    _putenv_s("PS3_NET_ONLINE", "");
#else
    (void)data_dir;
#endif
}
