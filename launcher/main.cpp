// MLB 16 Recomp Launcher
//
// A small, isolated Win32 front-end for MLB16Recomp.exe. It never links against
// the runtime: it only validates the user's game files, sets the environment
// variables / arguments the runtime already understands, and starts the process.
//
// Runtime contract (see ../main.cpp, ../iso_vfs.c and the D3D12 backend):
//   --game                 .iso path or extracted dump root (folder containing PS3_GAME)
//   --eboot                decrypted EBOOT.ELF (absolute path)
//   PS3_ISO_PATH           path to a .iso, read in place by iso_vfs (no extraction)
//   PS3_ISO_DKEY           32-hex disc key (required for encrypted Redump ISOs)
//   PS3_VFS_ROOT           extracted dump root (the folder that contains PS3_GAME)
//   --unlock-fps           disable VSync and unlock the 60 FPS cap
//   D3D12_VSYNC=0          present without waiting for vblank
//   PS3RECOMP_GCM_FLIP_PACING  adaptive (60 FPS) or unlimited (unlocked)
//   PS3RECOMP_ANISO        anisotropic filtering level (0..16, runtime default 8)
//   PS3RECOMP_RENDER_WIDTH internal render width in pixels (e.g. 1280..3840)
//   PS3_WINDOW_WIDTH       window client width in pixels (default 1280)
//   PS3_WINDOW_HEIGHT      window client height in pixels (default 720)
//   PS3_FULLSCREEN=1       borderless fullscreen on the current display
//   working directory      the runtime's own folder (it uses vfs\ and gamedata\ relative paths)

#ifndef UNICODE
#define UNICODE
#endif
#ifndef _UNICODE
#define _UNICODE
#endif
#define WIN32_LEAN_AND_MEAN
#include <algorithm>
using std::max;
using std::min;
#include <winsock2.h>
#include <ws2tcpip.h>
#include <windows.h>
#include <windowsx.h>
#include <shellapi.h>
#include <shlobj.h>
#include <dwmapi.h>
#include <gdiplus.h>

#include "../iso_vfs.h"  // existing ISO reader from the runtime (used only to pull EBOOT.BIN out of the ISO)

#include <map>
#include <string>
#include <vector>

using namespace Gdiplus;

static const wchar_t* kLauncherVersion = L"1.0.0";
static const wchar_t* kTitleId = L"BCUS01089";

// ---------------------------------------------------------------------------
// Palette
// ---------------------------------------------------------------------------
static const Color cBg(255, 11, 13, 20);
static const Color cBar(255, 15, 18, 28);
static const Color cCard(255, 21, 25, 38);
static const Color cBorder(255, 36, 42, 62);
static const Color cField(255, 18, 21, 32);
static const Color cText(255, 243, 245, 249);
static const Color cMuted(255, 156, 165, 185);
static const Color cAccent(255, 59, 100, 246);
static const Color cAccentHi(255, 96, 140, 250);
static const Color cAccentDim(255, 58, 48, 92);
static const Color cOk(255, 34, 197, 94);
static const Color cWarn(255, 251, 191, 36);
static const Color cFail(255, 248, 113, 113);
static const Color cBtn(255, 30, 35, 52);
static const Color cBtnHi(255, 40, 47, 70);

// ---------------------------------------------------------------------------
// State
// ---------------------------------------------------------------------------
enum Level { L_OK, L_WARN, L_FAIL };
struct Check {
    Level level;
    std::wstring text;
};

enum HitId {
    ID_NONE = 0,
    ID_ISO,
    ID_DIR,
    ID_ELF,
    ID_ELF_AUTO,
    ID_VSYNC,
    ID_UNLOCK_FPS,
    ID_FULLSCREEN,
    ID_RES0,                     // ..ID_RES0+4
    ID_OUTRES0 = ID_RES0 + 8,    // ..ID_OUTRES0+4
    ID_ANISO0 = ID_OUTRES0 + 8,  // ..ID_ANISO0+4
    ID_MSAA0 = ID_ANISO0 + 8,    // ..ID_MSAA0+2
    ID_SMAA = ID_MSAA0 + 4,
    ID_LAUNCH,
    ID_LOG,
    ID_TAB_PLAY,
    ID_TAB_SET,
    ID_EXTRACT,
    ID_OPENPREP,
};
static const int kAniso[5] = {0, 2, 4, 8, 16};
static const wchar_t* kAnisoLabel[5] = {L"Off", L"2x", L"4x", L"8x", L"16x"};
static const int kMsaa[3] = {0, 2, 4};
static const wchar_t* kMsaaLabel[3] = {L"Off", L"2x", L"4x"};
static const int kResW[5] = {1280, 1600, 1920, 2560, 3840};
static const int kResH[5] = {720, 900, 1080, 1440, 2160};
static const wchar_t* kResLabel[5] = {L"720p", L"900p", L"1080p", L"1440p", L"4K"};
static const wchar_t* kResDesc[5] = {L"1280\u00d7720", L"1600\u00d7900", L"1920\u00d71080", L"2560\u00d71440", L"3840\u00d72160"};

struct Hit {
    RectF r;
    int id;
};

struct State {
    // persisted
    std::wstring source;      // .iso file or extracted folder
    std::wstring elfOverride; // user-chosen EBOOT.ELF (empty = auto-detect)
    bool vsync = true;
    bool unlockFps = false;
    bool fullscreen = false;
    int resIdx = 0;    // 1280x720 (internal render resolution)
    int outResIdx = 0; // 1280x720 (output window resolution)
    int anisoIdx = 3;  // 8x, the runtime's own default
    int msaaIdx = 2;   // 4x hardware MSAA on RSX-antialiased surfaces
    bool smaa = true;  // SMAA 1x post-processing pass

    // derived by validate()
    std::wstring runtimeExe;
    std::wstring runtimeDir;
    std::wstring runtimeVersion;
    std::wstring serverDir;
    std::wstring serverRunner;
    std::wstring serverRunnerArgs;
    bool serverRunnerIsExe = false;
    bool serverRunnerProbed = false;
    std::wstring probedServerDir;
    bool isIso = false;
    std::wstring dumpRoot;  // normalized root (folder mode)
    std::wstring elf;       // resolved EBOOT.ELF
    std::wstring dkey;      // from .dkey sidecar or PS3_ISO_DKEY (ISO mode)
    std::vector<Check> checks;
    bool ready = false;

    // runtime
    bool running = false;
    HANDLE serverProc = nullptr;
    DWORD startTick = 0;
    std::wstring message;
    Level messageLevel = L_OK;
    bool messageInSettings = false;
    bool haveLog = false;
    bool extracting = false;

    // ui
    std::vector<Hit> hits;
    int hover = ID_NONE;
    float scale = 1.0f;
    int tab = 0;
    HWND hwnd = nullptr;
} g;

static const int kW = 1040;
static const int kH = 660;
static const UINT WM_GAME_EXIT = WM_APP + 1;

// ---------------------------------------------------------------------------
// Small file helpers
// ---------------------------------------------------------------------------
static bool FileExists(const std::wstring& p) {
    DWORD a = GetFileAttributesW(p.c_str());
    return a != INVALID_FILE_ATTRIBUTES && !(a & FILE_ATTRIBUTE_DIRECTORY);
}
static bool DirExists(const std::wstring& p) {
    DWORD a = GetFileAttributesW(p.c_str());
    return a != INVALID_FILE_ATTRIBUTES && (a & FILE_ATTRIBUTE_DIRECTORY);
}
static std::wstring Join(const std::wstring& a, const std::wstring& b) {
    if (a.empty()) return b;
    wchar_t c = a.back();
    return (c == L'\\' || c == L'/') ? a + b : a + L"\\" + b;
}
static std::wstring DirOf(const std::wstring& p) {
    size_t i = p.find_last_of(L"\\/");
    return i == std::wstring::npos ? L"" : p.substr(0, i);
}
static std::wstring BaseOf(const std::wstring& p) {
    size_t i = p.find_last_of(L"\\/");
    return i == std::wstring::npos ? p : p.substr(i + 1);
}
static std::wstring StripExtension(std::wstring p) {
    size_t dot = p.find_last_of(L'.');
    size_t slash = p.find_last_of(L"\\/");
    if (dot != std::wstring::npos && (slash == std::wstring::npos || dot > slash)) p.resize(dot);
    return p;
}
static std::wstring Absolute(const std::wstring& p) {
    wchar_t buf[MAX_PATH * 4];
    DWORD n = GetFullPathNameW(p.c_str(), (DWORD)_countof(buf), buf, nullptr);
    return (n && n < _countof(buf)) ? std::wstring(buf) : p;
}
static bool EqualsNoCase(const std::wstring& a, const std::wstring& b) {
    return CompareStringOrdinal(a.c_str(), (int)a.size(), b.c_str(), (int)b.size(), TRUE) == CSTR_EQUAL;
}
static std::wstring Lower(std::wstring s) {
    for (auto& c : s) c = (wchar_t)towlower(c);
    return s;
}
static bool ReadBytes(const std::wstring& path, ULONGLONG offset, void* out, DWORD len, DWORD* got = nullptr) {
    HANDLE h = CreateFileW(path.c_str(), GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, nullptr,
                           OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (h == INVALID_HANDLE_VALUE) return false;
    LARGE_INTEGER li;
    li.QuadPart = (LONGLONG)offset;
    DWORD n = 0;
    bool ok = SetFilePointerEx(h, li, nullptr, FILE_BEGIN) && ReadFile(h, out, len, &n, nullptr);
    CloseHandle(h);
    if (got) *got = n;
    return ok;
}
static ULONGLONG FileSize(const std::wstring& path) {
    WIN32_FILE_ATTRIBUTE_DATA d;
    if (!GetFileAttributesExW(path.c_str(), GetFileExInfoStandard, &d)) return 0;
    return ((ULONGLONG)d.nFileSizeHigh << 32) | d.nFileSizeLow;
}
static std::wstring FromUtf8(const std::string& s) {
    if (s.empty()) return L"";
    int n = MultiByteToWideChar(CP_UTF8, 0, s.data(), (int)s.size(), nullptr, 0);
    std::wstring w(n, 0);
    MultiByteToWideChar(CP_UTF8, 0, s.data(), (int)s.size(), &w[0], n);
    return w;
}
static std::wstring SysError(DWORD e) {
    wchar_t* buf = nullptr;
    FormatMessageW(FORMAT_MESSAGE_ALLOCATE_BUFFER | FORMAT_MESSAGE_FROM_SYSTEM | FORMAT_MESSAGE_IGNORE_INSERTS,
                   nullptr, e, 0, (LPWSTR)&buf, 0, nullptr);
    std::wstring s = buf ? buf : L"Unknown error";
    if (buf) LocalFree(buf);
    while (!s.empty() && (s.back() == L'\r' || s.back() == L'\n' || s.back() == L' ')) s.pop_back();
    return s + L" (error " + std::to_wstring(e) + L")";
}

static std::wstring SettingsDir() {
    wchar_t buf[MAX_PATH];
    std::wstring base;
    if (SUCCEEDED(SHGetFolderPathW(nullptr, CSIDL_APPDATA, nullptr, 0, buf))) base = buf;
    std::wstring dir = Join(base, L"MLB16Launcher");
    CreateDirectoryW(dir.c_str(), nullptr);
    return dir;
}
static std::wstring SettingsFile() { return Join(SettingsDir(), L"launcher.ini"); }
static std::wstring LogFile() { return Join(SettingsDir(), L"last_run.log"); }
static std::wstring ServerLogFile() { return Join(SettingsDir(), L"server.log"); }

static const uint16_t kDefaultServerPort = 10218;

static bool IsLocalServerListening(uint16_t port = kDefaultServerPort) {
    SOCKET s = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (s == INVALID_SOCKET) return false;
    u_long nonblock = 1;
    ioctlsocket(s, FIONBIO, &nonblock);
    sockaddr_in addr = {};
    addr.sin_family = AF_INET;
    addr.sin_port = htons(port);
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    int r = connect(s, (sockaddr*)&addr, sizeof(addr));
    bool ok = false;
    if (r == 0) {
        ok = true;
    } else if (WSAGetLastError() == WSAEWOULDBLOCK) {
        fd_set wfds;
        FD_ZERO(&wfds);
        FD_SET(s, &wfds);
        timeval tv = {0, 150000};
        if (select(0, nullptr, &wfds, nullptr, &tv) > 0) {
            int err = 0;
            int len = sizeof(err);
            if (getsockopt(s, SOL_SOCKET, SO_ERROR, (char*)&err, &len) == 0 && err == 0) ok = true;
        }
    }
    closesocket(s);
    return ok;
}

static void NotifyServerWatchPid(uint16_t port, DWORD pid) {
    SOCKET s = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (s == INVALID_SOCKET) return;
    DWORD timeoutMs = 500;
    setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, (const char*)&timeoutMs, sizeof(timeoutMs));
    setsockopt(s, SOL_SOCKET, SO_SNDTIMEO, (const char*)&timeoutMs, sizeof(timeoutMs));
    sockaddr_in addr = {};
    addr.sin_family = AF_INET;
    addr.sin_port = htons(port);
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (connect(s, (sockaddr*)&addr, sizeof(addr)) == 0) {
        std::string req = "GET /_watch_pid?pid=" + std::to_string(pid) +
                          " HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n";
        send(s, req.data(), (int)req.size(), 0);
        char buf[128];
        recv(s, buf, sizeof(buf), 0);
    }
    closesocket(s);
}

static void StopOwnedServer() {
    if (!g.serverProc) return;
    if (WaitForSingleObject(g.serverProc, 0) == WAIT_TIMEOUT) {
        TerminateProcess(g.serverProc, 0);
        WaitForSingleObject(g.serverProc, 1000);
    }
    CloseHandle(g.serverProc);
    g.serverProc = nullptr;
}

static bool ProbePythonRunner(const std::wstring& exe, const std::wstring& extraArgs) {
    SECURITY_ATTRIBUTES sa = {sizeof(sa), nullptr, TRUE};
    HANDLE nul = CreateFileW(L"NUL", GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE, &sa,
                             OPEN_EXISTING, 0, nullptr);
    if (nul == INVALID_HANDLE_VALUE) return false;
    std::wstring cmd = L"\"" + exe + L"\"";
    if (!extraArgs.empty()) cmd += L" " + extraArgs;
    cmd += L" --version";
    std::vector<wchar_t> buf(cmd.begin(), cmd.end());
    buf.push_back(0);
    STARTUPINFOW si = {sizeof(si)};
    si.dwFlags = STARTF_USESTDHANDLES;
    si.hStdInput = nul;
    si.hStdOutput = nul;
    si.hStdError = nul;
    PROCESS_INFORMATION pi = {};
    BOOL ok = CreateProcessW(nullptr, buf.data(), nullptr, nullptr, TRUE, CREATE_NO_WINDOW, nullptr, nullptr, &si, &pi);
    CloseHandle(nul);
    if (!ok) return false;
    CloseHandle(pi.hThread);
    DWORD wait = WaitForSingleObject(pi.hProcess, 2000);
    DWORD code = 1;
    if (wait == WAIT_OBJECT_0) GetExitCodeProcess(pi.hProcess, &code);
    else TerminateProcess(pi.hProcess, 1);
    CloseHandle(pi.hProcess);
    return (wait == WAIT_OBJECT_0 && code == 0);
}

static void FindServerLayout() {
    wchar_t self[MAX_PATH * 2];
    GetModuleFileNameW(nullptr, self, (DWORD)_countof(self));
    std::wstring selfDir = DirOf(self);

    std::wstring foundDir;
    std::vector<std::wstring> dirCands;
    if (!g.runtimeDir.empty()) {
        dirCands.push_back(Join(g.runtimeDir, L"server"));
        dirCands.push_back(Join(DirOf(g.runtimeDir), L"server"));
    }
    dirCands.push_back(Join(selfDir, L"server"));
    dirCands.push_back(Join(DirOf(selfDir), L"server"));
    for (auto& d : dirCands) {
        if (FileExists(Join(d, L"server.py")) || FileExists(Join(d, L"mlb16_server.exe"))) {
            foundDir = Absolute(d);
            break;
        }
    }
    g.serverDir = foundDir;

    if (g.serverRunnerProbed && g.probedServerDir == g.serverDir && !g.serverRunner.empty()) return;

    g.serverRunner.clear();
    g.serverRunnerArgs.clear();
    g.serverRunnerIsExe = false;
    g.serverRunnerProbed = true;
    g.probedServerDir = g.serverDir;

    std::vector<std::wstring> exeCands;
    if (!g.serverDir.empty()) exeCands.push_back(Join(g.serverDir, L"mlb16_server.exe"));
    if (!g.runtimeDir.empty()) exeCands.push_back(Join(g.runtimeDir, L"mlb16_server.exe"));
    exeCands.push_back(Join(selfDir, L"mlb16_server.exe"));
    for (auto& e : exeCands) {
        if (FileExists(e)) {
            g.serverRunner = Absolute(e);
            g.serverRunnerIsExe = true;
            return;
        }
    }

    if (g.serverDir.empty() || !FileExists(Join(g.serverDir, L"server.py"))) return;

    std::wstring bundledPy = Join(g.serverDir, L"python\\python.exe");
    if (FileExists(bundledPy)) {
        g.serverRunner = Absolute(bundledPy);
        return;
    }

    wchar_t buf[MAX_PATH * 2];
    if (SearchPathW(nullptr, L"python.exe", nullptr, (DWORD)_countof(buf), buf, nullptr) &&
        ProbePythonRunner(buf, L"")) {
        g.serverRunner = buf;
        return;
    }
    if (SearchPathW(nullptr, L"python3.exe", nullptr, (DWORD)_countof(buf), buf, nullptr) &&
        ProbePythonRunner(buf, L"")) {
        g.serverRunner = buf;
        return;
    }
    if (SearchPathW(nullptr, L"py.exe", nullptr, (DWORD)_countof(buf), buf, nullptr) &&
        ProbePythonRunner(buf, L"-3")) {
        g.serverRunner = buf;
        g.serverRunnerArgs = L"-3";
    }
}

static bool EnsureLocalServerStarted(bool& launchedByUs) {
    launchedByUs = false;
    if (IsLocalServerListening(kDefaultServerPort)) return true;
    if (g.serverRunner.empty()) return false;

    std::wstring workDir = !g.serverDir.empty() ? DirOf(g.serverDir) : g.runtimeDir;
    if (workDir.empty()) workDir = g.serverDir;

    SECURITY_ATTRIBUTES sa = {sizeof(sa), nullptr, TRUE};
    HANDLE log = CreateFileW(ServerLogFile().c_str(), GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE, &sa,
                             CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
    HANDLE nul = CreateFileW(L"NUL", GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, &sa, OPEN_EXISTING, 0, nullptr);

    if (!g.serverRunnerIsExe && !g.serverDir.empty()) {
        std::wstring extractPy = Join(g.serverDir, L"extract_disc_assets.py");
        std::wstring contentDir = Join(g.serverDir, L"content");
        bool needExtract = !FileExists(Join(contentDir, L"live_roster.zip")) ||
                           !FileExists(Join(contentDir, L"item_data_client.xml"));
        if (FileExists(extractPy) && needExtract && !g.source.empty()) {
            std::wstring ecmd = L"\"" + g.serverRunner + L"\"";
            if (!g.serverRunnerArgs.empty()) ecmd += L" " + g.serverRunnerArgs;
            ecmd += L" -B \"" + extractPy + L"\" --out \"" + contentDir + L"\"";
            if (g.isIso) {
                ecmd += L" --iso \"" + Absolute(g.source) + L"\"";
                if (!g.dkey.empty()) ecmd += L" --dkey \"" + g.dkey + L"\"";
            } else if (!g.dumpRoot.empty()) {
                ecmd += L" --dump \"" + Absolute(g.dumpRoot) + L"\"";
            }
            std::vector<wchar_t> ebuf(ecmd.begin(), ecmd.end());
            ebuf.push_back(0);
            STARTUPINFOW esi = {sizeof(esi)};
            esi.dwFlags = STARTF_USESTDHANDLES;
            esi.hStdInput = nul;
            esi.hStdOutput = log;
            esi.hStdError = log;
            PROCESS_INFORMATION epi = {};
            if (CreateProcessW(nullptr, ebuf.data(), nullptr, nullptr, TRUE, CREATE_NO_WINDOW, nullptr,
                               workDir.empty() ? nullptr : workDir.c_str(), &esi, &epi)) {
                WaitForSingleObject(epi.hProcess, 30000);
                CloseHandle(epi.hThread);
                CloseHandle(epi.hProcess);
            }
        }
    }

    std::wstring scmd = L"\"" + g.serverRunner + L"\"";
    if (!g.serverRunnerIsExe) {
        if (!g.serverRunnerArgs.empty()) scmd += L" " + g.serverRunnerArgs;
        scmd += L" -B \"" + Join(g.serverDir, L"server.py") + L"\"";
    }
    scmd += L" --port " + std::to_wstring(kDefaultServerPort) + L" --profile player --allow-watch-pid";
    std::vector<wchar_t> sbuf(scmd.begin(), scmd.end());
    sbuf.push_back(0);

    STARTUPINFOW ssi = {sizeof(ssi)};
    ssi.dwFlags = STARTF_USESTDHANDLES;
    ssi.hStdInput = nul;
    ssi.hStdOutput = log;
    ssi.hStdError = log;
    PROCESS_INFORMATION spi = {};
    BOOL started = CreateProcessW(nullptr, sbuf.data(), nullptr, nullptr, TRUE, CREATE_NO_WINDOW, nullptr,
                                  workDir.empty() ? nullptr : workDir.c_str(), &ssi, &spi);
    if (log != INVALID_HANDLE_VALUE) CloseHandle(log);
    if (nul != INVALID_HANDLE_VALUE) CloseHandle(nul);
    if (!started) return false;

    CloseHandle(spi.hThread);
    for (int i = 0; i < 40; i++) {
        if (IsLocalServerListening(kDefaultServerPort)) {
            g.serverProc = spi.hProcess;
            launchedByUs = true;
            return true;
        }
        if (WaitForSingleObject(spi.hProcess, 0) != WAIT_TIMEOUT) break;
        Sleep(100);
    }
    if (WaitForSingleObject(spi.hProcess, 0) == WAIT_TIMEOUT) {
        TerminateProcess(spi.hProcess, 0);
        WaitForSingleObject(spi.hProcess, 1000);
    }
    CloseHandle(spi.hProcess);
    return false;
}
static std::wstring PreparedDir() {
    std::wstring d = Join(SettingsDir(), L"prepared");
    CreateDirectoryW(d.c_str(), nullptr);
    return d;
}

// ---------------------------------------------------------------------------
// Persistence
// ---------------------------------------------------------------------------
static std::wstring IniGet(const wchar_t* key, const wchar_t* def = L"") {
    wchar_t buf[2048];
    GetPrivateProfileStringW(L"launcher", key, def, buf, _countof(buf), SettingsFile().c_str());
    return buf;
}
static void IniSet(const wchar_t* key, const std::wstring& v) {
    WritePrivateProfileStringW(L"launcher", key, v.c_str(), SettingsFile().c_str());
}
static void LoadSettings() {
    g.source = IniGet(L"source");
    g.elfOverride = IniGet(L"eboot");
    g.vsync = IniGet(L"vsync", L"1") != L"0";
    g.unlockFps = IniGet(L"unlock_fps", L"0") == L"1";
    g.fullscreen = IniGet(L"fullscreen", L"0") == L"1";
    {
        std::wstring res = IniGet(L"resolution", L"1280x720");
        g.resIdx = 0;
        for (int i = 0; i < 5; i++) {
            std::wstring wh = std::to_wstring(kResW[i]) + L"x" + std::to_wstring(kResH[i]);
            if (res == wh || res == kResLabel[i]) g.resIdx = i;
        }
    }
    {
        std::wstring outRes = IniGet(L"output_resolution", L"");
        if (outRes.empty()) {
            g.outResIdx = g.resIdx;
        } else {
            g.outResIdx = g.resIdx;
            for (int i = 0; i < 5; i++) {
                std::wstring wh = std::to_wstring(kResW[i]) + L"x" + std::to_wstring(kResH[i]);
                if (outRes == wh || outRes == kResLabel[i]) g.outResIdx = i;
            }
        }
    }
    int a = _wtoi(IniGet(L"anisotropy", L"8").c_str());
    g.anisoIdx = 3;
    for (int i = 0; i < 5; i++)
        if (kAniso[i] == a) g.anisoIdx = i;
    int m = _wtoi(IniGet(L"msaa", L"4").c_str());
    g.msaaIdx = 2;
    for (int i = 0; i < 3; i++)
        if (kMsaa[i] == m) g.msaaIdx = i;
    g.smaa = IniGet(L"smaa", L"1") != L"0";
}
static void SaveSettings() {
    IniSet(L"source", g.source);
    IniSet(L"eboot", g.elfOverride);
    IniSet(L"vsync", g.vsync ? L"1" : L"0");
    IniSet(L"unlock_fps", g.unlockFps ? L"1" : L"0");
    IniSet(L"fullscreen", g.fullscreen ? L"1" : L"0");
    IniSet(L"resolution", std::to_wstring(kResW[g.resIdx]) + L"x" + std::to_wstring(kResH[g.resIdx]));
    IniSet(L"output_resolution", std::to_wstring(kResW[g.outResIdx]) + L"x" + std::to_wstring(kResH[g.outResIdx]));
    IniSet(L"anisotropy", std::to_wstring(kAniso[g.anisoIdx]));
    IniSet(L"msaa", std::to_wstring(kMsaa[g.msaaIdx]));
    IniSet(L"smaa", g.smaa ? L"1" : L"0");
}

// ---------------------------------------------------------------------------
// Runtime discovery
// ---------------------------------------------------------------------------
static void FindRuntime() {
    wchar_t self[MAX_PATH * 2];
    GetModuleFileNameW(nullptr, self, (DWORD)_countof(self));
    std::wstring dir = DirOf(self);
    const std::wstring cands[] = {
        dir,
        Join(dir, L"build"),
        Join(DirOf(dir), L"build"),
        DirOf(dir),
    };
    g.runtimeExe.clear();
    g.runtimeDir.clear();
    for (auto& c : cands) {
        std::wstring exe = Join(c, L"MLB16Recomp.exe");
        if (FileExists(exe)) {
            g.runtimeExe = Absolute(exe);
            g.runtimeDir = DirOf(g.runtimeExe);
            break;
        }
    }
    // Version: first heading of RELEASE_NOTES.md next to the runtime (or one level up).
    g.runtimeVersion.clear();
    if (!g.runtimeDir.empty()) {
        for (auto& d : {g.runtimeDir, DirOf(g.runtimeDir)}) {
            std::wstring notes = Join(d, L"RELEASE_NOTES.md");
            char buf[256] = {};
            DWORD n = 0;
            if (FileExists(notes) && ReadBytes(notes, 0, buf, sizeof(buf) - 1, &n)) {
                std::string line(buf, n);
                line = line.substr(0, line.find('\n'));
                size_t p = line.find_last_of(' ');
                if (p != std::string::npos) {
                    std::string v = line.substr(p + 1);
                    while (!v.empty() && (v.back() == '\r')) v.pop_back();
                    if (!v.empty() && isdigit((unsigned char)v[0])) {
                        g.runtimeVersion = FromUtf8(v);
                        break;
                    }
                }
            }
        }
    }
}

// ---------------------------------------------------------------------------
// Validation
// ---------------------------------------------------------------------------
static std::wstring FormatSize(ULONGLONG b) {
    wchar_t buf[64];
    swprintf_s(buf, L"%.1f GB", (double)b / (1024.0 * 1024.0 * 1024.0));
    return buf;
}

// Accepts <root> (contains PS3_GAME) or <root>\PS3_GAME, like the runtime does.
static std::wstring NormalizeDumpRoot(std::wstring p) {
    while (p.size() > 3 && (p.back() == L'\\' || p.back() == L'/')) p.pop_back();
    if (DirExists(Join(p, L"PS3_GAME"))) return p;
    if (EqualsNoCase(BaseOf(p), L"PS3_GAME")) return DirOf(p);
    return p;
}

static bool FileContains(const std::wstring& path, const char* needle) {
    std::vector<char> buf(256 * 1024);
    DWORD n = 0;
    if (!ReadBytes(path, 0, buf.data(), (DWORD)buf.size(), &n)) return false;
    std::string s(buf.data(), n);
    return s.find(needle) != std::string::npos;
}

// 0 = valid ELF, 1 = encrypted SELF, 2 = something else / unreadable
static int ClassifyElf(const std::wstring& path) {
    unsigned char h[20] = {};
    DWORD n = 0;
    if (!ReadBytes(path, 0, h, sizeof(h), &n) || n < 20) return 2;
    if (h[0] == 'S' && h[1] == 'C' && h[2] == 'E') return 1;
    if (h[0] == 0x7F && h[1] == 'E' && h[2] == 'L' && h[3] == 'F') return 0;
    return 2;
}

static std::wstring ExtractHexKey(const char* buf, DWORD n) {
    std::wstring key;
    for (DWORD i = 0; i < n && key.size() < 32; i++)
        if (isxdigit((unsigned char)buf[i])) key += (wchar_t)buf[i];
    return key.size() == 32 ? key : L"";
}

static std::wstring ReadDkeyFile(const std::wstring& path) {
    char buf[128] = {};
    DWORD n = 0;
    if (!FileExists(path) || !ReadBytes(path, 0, buf, sizeof(buf) - 1, &n)) return L"";
    return ExtractHexKey(buf, n);
}

static std::wstring ReadEnvDkey() {
    wchar_t buf[128] = {};
    DWORD n = GetEnvironmentVariableW(L"PS3_ISO_DKEY", buf, (DWORD)_countof(buf));
    if (n == 0 || n >= _countof(buf)) return L"";
    std::wstring key;
    for (DWORD i = 0; i < n && key.size() < 32; i++)
        if (isxdigit((unsigned char)buf[i])) key += buf[i];
    return key.size() == 32 ? key : L"";
}

static void Validate() {
    g.checks.clear();
    g.isIso = false;
    g.dumpRoot.clear();
    g.elf.clear();
    g.dkey.clear();
    auto add = [](Level l, std::wstring t) { g.checks.push_back({l, std::move(t)}); };

    FindRuntime();
    if (g.runtimeExe.empty())
        add(L_FAIL, L"MLB16Recomp.exe not found. Place the launcher next to it.");
    else
        add(L_OK, L"Runtime found: " + BaseOf(g.runtimeExe));

    if (g.source.empty()) {
        add(L_FAIL, L"No game selected. Choose an ISO or an extracted folder.");
    } else if (FileExists(g.source)) {
        g.isIso = true;
        std::wstring ext = Lower(g.source.size() >= 4 ? g.source.substr(g.source.size() - 4) : L"");
        ULONGLONG sz = FileSize(g.source);
        unsigned char sig[5] = {};
        DWORD n = 0;
        bool hasSig = ReadBytes(g.source, 16ull * 2048 + 1, sig, 5, &n) && n == 5 && memcmp(sig, "CD001", 5) == 0;
        if (ext != L".iso")
            add(L_FAIL, L"Selected file is not an .iso: " + BaseOf(g.source));
        else if (sz < (64ull << 20))
            add(L_FAIL, L"ISO is too small to be a game disc (" + std::to_wstring(sz >> 20) + L" MB).");
        else if (!hasSig)
            add(L_WARN, L"ISO has an unusual layout (no ISO9660 header). It may not load.");
        else
            add(L_OK, L"ISO image: " + BaseOf(g.source) + L" (" + FormatSize(sz) + L")");

        std::wstring dkeyName = BaseOf(StripExtension(g.source)) + L".dkey";
        g.dkey = ReadDkeyFile(StripExtension(g.source) + L".dkey");
        if (!g.dkey.empty()) {
            add(L_OK, L"Disc key loaded from the .dkey file next to the ISO.");
        } else {
            if (!g.runtimeDir.empty()) {
                g.dkey = ReadDkeyFile(Join(g.runtimeDir, dkeyName));
                if (g.dkey.empty()) g.dkey = ReadDkeyFile(Join(DirOf(g.runtimeDir), dkeyName));
            }
            if (!g.dkey.empty()) {
                add(L_OK, L"Disc key loaded from the .dkey file in the runtime folder.");
            } else {
                g.dkey = ReadEnvDkey();
                if (!g.dkey.empty()) {
                    add(L_OK, L"Disc key loaded from PS3_ISO_DKEY.");
                } else {
                    unsigned char s0[4] = {};
                    DWORD sn = 0;
                    bool isPlainIso = hasSig && ReadBytes(g.source, 0, s0, sizeof(s0), &sn) && sn == 4 &&
                                      s0[0] == 0 && s0[1] == 0 && s0[2] == 0 && s0[3] == 0;
                    if (isPlainIso)
                        add(L_OK, L"Decrypted ISO image (no disc key needed).");
                    else
                        add(L_FAIL, L"No .dkey file found. Encrypted MLB 16 ISOs require a .dkey or PS3_ISO_DKEY.");
                }
            }
        }
    } else if (DirExists(g.source)) {
        g.dumpRoot = NormalizeDumpRoot(g.source);
        std::wstring game = Join(g.dumpRoot, L"PS3_GAME");
        std::wstring sfo = Join(game, L"PARAM.SFO");
        std::wstring usr = Join(game, L"USRDIR");
        if (!DirExists(game)) {
            add(L_FAIL, L"No PS3_GAME folder found. Select the folder that contains PS3_GAME.");
        } else {
            add(L_OK, L"Game folder: " + g.dumpRoot);
            if (!FileExists(sfo))
                add(L_FAIL, L"PS3_GAME\\PARAM.SFO is missing.");
            else if (!FileContains(sfo, "BCUS01089"))
                add(L_FAIL, L"PARAM.SFO is not MLB 16 (expected BCUS01089).");
            else
                add(L_OK, L"PARAM.SFO matches MLB 16 (BCUS01089).");

            if (!DirExists(usr)) {
                add(L_FAIL, L"PS3_GAME\\USRDIR is missing.");
            } else {
                bool a = FileExists(Join(usr, L"SPECIALWAD.SDAT"));
                bool b = FileExists(Join(usr, L"SPECIALWADHDR.SDAT"));
                if (a && b)
                    add(L_OK, L"Game data present (USRDIR\\SPECIALWAD).");
                else
                    add(L_FAIL, L"USRDIR is incomplete: SPECIALWAD.SDAT / SPECIALWADHDR.SDAT missing.");
            }
        }
    } else {
        add(L_FAIL, L"Path no longer exists: " + g.source);
    }

    // Decrypted EBOOT.ELF: required by the runtime in every mode.
    std::vector<std::wstring> cands;
    if (!g.elfOverride.empty()) {
        cands.push_back(g.elfOverride);
    } else {
        if (!g.dumpRoot.empty()) {
            cands.push_back(Join(g.dumpRoot, L"PS3_GAME\\USRDIR\\EBOOT.ELF"));
            cands.push_back(Join(g.dumpRoot, L"EBOOT.ELF"));
        }
        if (g.isIso) cands.push_back(Join(DirOf(g.source), L"EBOOT.ELF"));
        if (g.isIso) cands.push_back(Join(PreparedDir(), L"EBOOT.elf"));
        if (!g.runtimeDir.empty()) {
            cands.push_back(Join(g.runtimeDir, L"EBOOT.elf"));
            cands.push_back(Join(DirOf(g.runtimeDir), L"EBOOT.elf"));
            cands.push_back(Join(g.runtimeDir, L"input\\EBOOT.ELF"));
            cands.push_back(Join(DirOf(g.runtimeDir), L"input\\EBOOT.ELF"));
        }
    }
    for (auto& c : cands)
        if (FileExists(c)) {
            g.elf = Absolute(c);
            break;
        }
    if (g.elf.empty()) {
        add(L_FAIL, g.elfOverride.empty() ? L"Decrypted EBOOT.ELF not found. Open Settings to prepare it."
                                          : L"Selected EBOOT.ELF no longer exists.");
    } else {
        int k = ClassifyElf(g.elf);
        if (k == 0)
            add(L_OK, L"Executable: " + BaseOf(g.elf) + L" (decrypted ELF)");
        else if (k == 1)
            add(L_FAIL, L"That file is an encrypted SELF. A decrypted EBOOT.ELF is required.");
        else
            add(L_FAIL, L"That file is not a valid ELF executable.");
    }

    FindServerLayout();
    if (IsLocalServerListening(kDefaultServerPort))
        add(L_OK, L"Online / Diamond Dynasty: Server already running (127.0.0.1:10218).");
    else if (!g.serverRunner.empty())
        add(L_OK, L"Online / Diamond Dynasty: Ready (starts automatically).");
    else
        add(L_WARN, L"Online / Diamond Dynasty: Offline only (Python 3 or server folder not found).");

    g.ready = true;
    for (auto& c : g.checks)
        if (c.level == L_FAIL) g.ready = false;
}

// ---------------------------------------------------------------------------
// Native file dialogs
// ---------------------------------------------------------------------------
static bool PickPath(HWND owner, bool folder, const wchar_t* title, const COMDLG_FILTERSPEC* filters, UINT nfilters,
                     std::wstring& out) {
    IFileOpenDialog* dlg = nullptr;
    if (FAILED(CoCreateInstance(CLSID_FileOpenDialog, nullptr, CLSCTX_INPROC_SERVER, IID_PPV_ARGS(&dlg)))) return false;
    DWORD opts = 0;
    dlg->GetOptions(&opts);
    opts |= FOS_FORCEFILESYSTEM | FOS_PATHMUSTEXIST;
    if (folder) opts |= FOS_PICKFOLDERS;
    else opts |= FOS_FILEMUSTEXIST;
    dlg->SetOptions(opts);
    dlg->SetTitle(title);
    if (!folder && filters) dlg->SetFileTypes(nfilters, filters);
    bool ok = false;
    if (SUCCEEDED(dlg->Show(owner))) {
        IShellItem* item = nullptr;
        if (SUCCEEDED(dlg->GetResult(&item))) {
            PWSTR p = nullptr;
            if (SUCCEEDED(item->GetDisplayName(SIGDN_FILESYSPATH, &p))) {
                out = p;
                CoTaskMemFree(p);
                ok = true;
            }
            item->Release();
        }
    }
    dlg->Release();
    return ok;
}

static void SetSource(const std::wstring& p) {
    g.source = p;
    g.elfOverride.clear();
    g.message.clear();
    SaveSettings();
    Validate();
}

// ---------------------------------------------------------------------------
// Launching
// ---------------------------------------------------------------------------
static std::wstring ReadLogTail() {
    HANDLE h = CreateFileW(LogFile().c_str(), GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, nullptr, OPEN_EXISTING,
                           FILE_ATTRIBUTE_NORMAL, nullptr);
    if (h == INVALID_HANDLE_VALUE) return L"";
    LARGE_INTEGER sz;
    GetFileSizeEx(h, &sz);
    LONGLONG want = min<LONGLONG>(sz.QuadPart, 4096);
    LARGE_INTEGER pos;
    pos.QuadPart = sz.QuadPart - want;
    SetFilePointerEx(h, pos, nullptr, FILE_BEGIN);
    std::string buf((size_t)want, 0);
    DWORD n = 0;
    ReadFile(h, &buf[0], (DWORD)want, &n, nullptr);
    CloseHandle(h);
    buf.resize(n);
    // last 2 non-empty lines
    std::vector<std::string> lines;
    size_t s = 0;
    while (s < buf.size()) {
        size_t e = buf.find('\n', s);
        if (e == std::string::npos) e = buf.size();
        std::string l = buf.substr(s, e - s);
        while (!l.empty() && (l.back() == '\r' || l.back() == ' ')) l.pop_back();
        if (!l.empty()) lines.push_back(l);
        s = e + 1;
    }
    std::wstring out;
    size_t from = lines.size() > 2 ? lines.size() - 2 : 0;
    for (size_t i = from; i < lines.size(); i++) out += (out.empty() ? L"" : L"\n") + FromUtf8(lines[i].substr(0, 160));
    return out;
}

static DWORD WINAPI WaitThread(LPVOID p) {
    HANDLE proc = (HANDLE)p;
    WaitForSingleObject(proc, INFINITE);
    DWORD code = 0;
    GetExitCodeProcess(proc, &code);
    CloseHandle(proc);
    PostMessageW(g.hwnd, WM_GAME_EXIT, (WPARAM)code, 0);
    return 0;
}

static void SetMessage(Level l, const std::wstring& m, bool inSettings = false) {
    g.messageInSettings = inSettings;
    g.messageLevel = l;
    g.message = m;
    InvalidateRect(g.hwnd, nullptr, FALSE);
}

static std::wstring QuoteArg(std::wstring a) {
    if (!a.empty() && a.back() == L'\\') a.push_back(L'\\');
    return L"\"" + a + L"\"";
}

static void Launch() {
    if (g.running) return;
    Validate();
    if (!g.ready) {
        SetMessage(L_FAIL, L"Cannot launch: the installation is not valid. See the status above.");
        InvalidateRect(g.hwnd, nullptr, FALSE);
        return;
    }

    // Environment block: current environment + the variables the runtime reads.
    std::map<std::wstring, std::wstring> env;  // key lower-cased for lookups
    std::map<std::wstring, std::wstring> names;
    if (LPWCH block = GetEnvironmentStringsW()) {
        for (LPWCH q = block; *q; q += wcslen(q) + 1) {
            std::wstring kv = q;
            size_t eq = kv.find(L'=', 1);
            if (eq == std::wstring::npos) continue;
            std::wstring k = kv.substr(0, eq);
            env[Lower(k)] = kv.substr(eq + 1);
            names[Lower(k)] = k;
        }
        FreeEnvironmentStringsW(block);
    }
    auto setv = [&](const wchar_t* k, const std::wstring& v) {
        env[Lower(k)] = v;
        names[Lower(k)] = k;
    };
    auto delv = [&](const wchar_t* k) {
        env.erase(Lower(k));
        names.erase(Lower(k));
    };
    if (g.isIso) {
        setv(L"PS3_ISO_PATH", Absolute(g.source));
        delv(L"PS3_VFS_ROOT");
        if (!g.dkey.empty()) setv(L"PS3_ISO_DKEY", g.dkey);
        else delv(L"PS3_ISO_DKEY");
    } else {
        setv(L"PS3_VFS_ROOT", Absolute(g.dumpRoot));
        delv(L"PS3_ISO_PATH");
        delv(L"PS3_ISO_DKEY");
    }
    bool launchedServer = false;
    bool onlineReady = EnsureLocalServerStarted(launchedServer);

    if (onlineReady) {
        setv(L"MLB16_LOCAL_SERVER", L"1");
        setv(L"MLB16_SERVER_HOST", L"127.0.0.1");
        setv(L"MLB16_SERVER_PORT", std::to_wstring(kDefaultServerPort));
    } else {
        delv(L"MLB16_LOCAL_SERVER");
    }

    if (g.unlockFps) {
        setv(L"D3D12_VSYNC", L"0");
        setv(L"PS3RECOMP_GCM_FLIP_PACING", L"unlimited");
    } else {
        setv(L"PS3RECOMP_GCM_FLIP_PACING", L"adaptive");
        if (g.vsync) delv(L"D3D12_VSYNC");
        else setv(L"D3D12_VSYNC", L"0");
    }
    setv(L"PS3RECOMP_ANISO", std::to_wstring(kAniso[g.anisoIdx]));
    setv(L"PS3RECOMP_MSAA", std::to_wstring(kMsaa[g.msaaIdx]));
    setv(L"PS3_AA", g.smaa ? L"smaa" : L"off");
    setv(L"PS3RECOMP_RENDER_WIDTH", std::to_wstring(kResW[g.resIdx]));
    setv(L"PS3_WINDOW_WIDTH", std::to_wstring(kResW[g.outResIdx]));
    setv(L"PS3_WINDOW_HEIGHT", std::to_wstring(kResH[g.outResIdx]));
    if (g.fullscreen) setv(L"PS3_FULLSCREEN", L"1");
    else delv(L"PS3_FULLSCREEN");
    delv(L"PS3RECOMP_TEX_MIPS");

    std::wstring envBlock;
    for (auto& kv : env) {
        envBlock += names[kv.first] + L"=" + kv.second;
        envBlock.push_back(L'\0');
    }
    envBlock.push_back(L'\0');

    // Redirect console output to a log so errors can be shown without a console window.
    SECURITY_ATTRIBUTES sa = {sizeof(sa), nullptr, TRUE};
    HANDLE log = CreateFileW(LogFile().c_str(), GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE, &sa, CREATE_ALWAYS,
                             FILE_ATTRIBUTE_NORMAL, nullptr);
    HANDLE nul = CreateFileW(L"NUL", GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, &sa, OPEN_EXISTING, 0, nullptr);

    STARTUPINFOW si = {sizeof(si)};
    si.dwFlags = STARTF_USESTDHANDLES;
    si.hStdInput = nul;
    si.hStdOutput = log;
    si.hStdError = log;
    PROCESS_INFORMATION pi = {};
    std::wstring gameArg = g.isIso ? Absolute(g.source) : Absolute(g.dumpRoot);
    std::wstring cmd = QuoteArg(g.runtimeExe) + L" --game " + QuoteArg(gameArg) + L" --eboot " + QuoteArg(g.elf);
    if (g.unlockFps) cmd += L" --unlock-fps";
    cmd += L" --msaa=" + std::to_wstring(kMsaa[g.msaaIdx]);
    cmd += g.smaa ? L" --aa=smaa" : L" --aa=off";
    if (onlineReady) cmd += L" --online --server-port=" + std::to_wstring(kDefaultServerPort);
    std::vector<wchar_t> cmdBuf(cmd.begin(), cmd.end());
    cmdBuf.push_back(0);

    BOOL ok = CreateProcessW(g.runtimeExe.c_str(), cmdBuf.data(), nullptr, nullptr, TRUE,
                             CREATE_UNICODE_ENVIRONMENT | CREATE_NO_WINDOW, (LPVOID)envBlock.data(),
                             g.runtimeDir.c_str(), &si, &pi);
    DWORD err = GetLastError();
    if (log != INVALID_HANDLE_VALUE) CloseHandle(log);
    if (nul != INVALID_HANDLE_VALUE) CloseHandle(nul);
    if (!ok) {
        if (launchedServer) StopOwnedServer();
        SetMessage(L_FAIL, L"Failed to start the game: " + SysError(err));
        return;
    }
    if (launchedServer) NotifyServerWatchPid(kDefaultServerPort, pi.dwProcessId);
    CloseHandle(pi.hThread);
    g.running = true;
    g.haveLog = true;
    g.startTick = GetTickCount();
    SetMessage(L_OK, onlineReady ? L"Game is running (Online / DD active). You can close this launcher."
                                 : L"Game is running (offline mode). You can close this launcher.");
    HANDLE t = CreateThread(nullptr, 0, WaitThread, pi.hProcess, 0, nullptr);
    if (t) CloseHandle(t);
}

// ---------------------------------------------------------------------------
// EBOOT.BIN extraction (self-invoked in a child process so the ISO reader's
// global state never outlives the operation).
//   MLB16Launcher.exe --extract-eboot <iso> <dkey|-> <out file>
// The EBOOT.BIN is still encrypted; decrypting it is left to a tool the user
// already has (e.g. RPCS3: Utilities > Decrypt PS3 Binaries).
// ---------------------------------------------------------------------------
static std::string ToAnsi(const std::wstring& w) {
    if (w.empty()) return "";
    int n = WideCharToMultiByte(CP_ACP, 0, w.c_str(), (int)w.size(), nullptr, 0, nullptr, nullptr);
    std::string s(n, 0);
    WideCharToMultiByte(CP_ACP, 0, w.c_str(), (int)w.size(), &s[0], n, nullptr, nullptr);
    return s;
}

static int ExtractEbootMain(const std::wstring& iso, const std::wstring& dkey, const std::wstring& out) {
    std::string isoA = ToAnsi(iso), keyA = ToAnsi(dkey);
    if (ps3_iso_init(isoA.c_str(), keyA.empty() ? nullptr : keyA.c_str()) != 0 || !ps3_iso_is_active()) return 2;
    int h = ps3_iso_open("/dev_bdvd/PS3_GAME/USRDIR/EBOOT.BIN");
    if (h <= 0) return 3;
    int64_t size = ps3_iso_size(h);
    if (size <= 0) {
        ps3_iso_close(h);
        return 3;
    }
    std::wstring tmp = out + L".tmp";
    HANDLE f = CreateFileW(tmp.c_str(), GENERIC_WRITE, 0, nullptr, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (f == INVALID_HANDLE_VALUE) {
        ps3_iso_close(h);
        return 4;
    }
    std::vector<char> buf(1 << 20);
    int64_t done = 0;
    int rc = 0;
    while (done < size) {
        int64_t n = ps3_iso_pread(h, (uint64_t)done, buf.data(), (uint64_t)min<int64_t>((int64_t)buf.size(), size - done));
        DWORD w = 0;
        if (n <= 0 || !WriteFile(f, buf.data(), (DWORD)n, &w, nullptr) || w != (DWORD)n) {
            rc = 5;
            break;
        }
        done += n;
    }
    ps3_iso_close(h);
    CloseHandle(f);
    if (rc == 0 && !MoveFileExW(tmp.c_str(), out.c_str(), MOVEFILE_REPLACE_EXISTING)) rc = 4;
    if (rc != 0) DeleteFileW(tmp.c_str());
    return rc;
}

static const UINT WM_EXTRACT_DONE = WM_APP + 2;

static DWORD WINAPI ExtractWait(LPVOID p) {
    HANDLE proc = (HANDLE)p;
    WaitForSingleObject(proc, INFINITE);
    DWORD code = 1;
    GetExitCodeProcess(proc, &code);
    CloseHandle(proc);
    PostMessageW(g.hwnd, WM_EXTRACT_DONE, (WPARAM)code, 0);
    return 0;
}

static void StartExtract() {
    if (g.extracting || !g.isIso) return;
    wchar_t self[MAX_PATH * 2];
    GetModuleFileNameW(nullptr, self, (DWORD)_countof(self));
    std::wstring out = Join(PreparedDir(), L"EBOOT.BIN");
    std::wstring cmd = L"\"" + std::wstring(self) + L"\" --extract-eboot \"" + Absolute(g.source) + L"\" \"" +
                       (g.dkey.empty() ? L"-" : g.dkey) + L"\" \"" + out + L"\"";
    std::vector<wchar_t> cb(cmd.begin(), cmd.end());
    cb.push_back(0);
    STARTUPINFOW si = {sizeof(si)};
    PROCESS_INFORMATION pi = {};
    if (!CreateProcessW(nullptr, cb.data(), nullptr, nullptr, FALSE, CREATE_NO_WINDOW, nullptr, nullptr, &si, &pi)) {
        SetMessage(L_FAIL, L"Could not start extraction: " + SysError(GetLastError()), true);
        return;
    }
    CloseHandle(pi.hThread);
    g.extracting = true;
    SetMessage(L_WARN, L"Extracting EBOOT.BIN from the ISO...", true);
    HANDLE t = CreateThread(nullptr, 0, ExtractWait, pi.hProcess, 0, nullptr);
    if (t) CloseHandle(t);
}

static void OnExtractDone(DWORD code) {
    g.extracting = false;
    std::wstring dir = PreparedDir();
    if (code == 0) {
        SetMessage(L_OK, L"EBOOT.BIN extracted. It is still encrypted: decrypt it with a tool you already have (e.g. RPCS3: "
                         L"Utilities > Decrypt PS3 Binaries). EBOOT.elf will appear next to it and is picked up automatically.", true);
        ShellExecuteW(g.hwnd, L"open", L"explorer.exe", (L"/select,\"" + Join(dir, L"EBOOT.BIN") + L"\"").c_str(), nullptr,
                      SW_SHOWNORMAL);
    } else {
        const wchar_t* why = code == 2   ? L"the ISO could not be opened"
                             : code == 3 ? L"PS3_GAME\\USRDIR\\EBOOT.BIN was not found in the ISO (wrong disc key or wrong game?)"
                             : code == 4 ? L"could not write the output file"
                                         : L"reading the ISO failed";
        SetMessage(L_FAIL, std::wstring(L"Extraction failed: ") + why + L".", true);
    }
    Validate();
    InvalidateRect(g.hwnd, nullptr, FALSE);
}

static void OnGameExit(DWORD code) {
    g.running = false;
    StopOwnedServer();
    DWORD secs = (GetTickCount() - g.startTick) / 1000;
    if (code == 0) {
        SetMessage(L_OK, L"Game closed.");
        return;
    }
    wchar_t hex[32];
    swprintf_s(hex, L"0x%08X", code);
    std::wstring m = L"The game exited with code " + std::wstring(hex) + L" after " + std::to_wstring(secs) + L"s.";
    std::wstring tail = ReadLogTail();
    if (!tail.empty()) m += L"\n" + tail;
    SetMessage(L_FAIL, m);
}

// ---------------------------------------------------------------------------
// Painting
// ---------------------------------------------------------------------------
static void RoundPath(GraphicsPath& p, RectF r, float rad) {
    float d = rad * 2;
    p.AddArc(r.X, r.Y, d, d, 180, 90);
    p.AddArc(r.GetRight() - d, r.Y, d, d, 270, 90);
    p.AddArc(r.GetRight() - d, r.GetBottom() - d, d, d, 0, 90);
    p.AddArc(r.X, r.GetBottom() - d, d, d, 90, 90);
    p.CloseFigure();
}
static void FillRR(Graphics& gr, RectF r, float rad, Color c) {
    GraphicsPath p;
    RoundPath(p, r, rad);
    SolidBrush b(c);
    gr.FillPath(&b, &p);
}
static void StrokeRR(Graphics& gr, RectF r, float rad, Color c, float w = 1.0f) {
    r.X += 0.5f;
    r.Y += 0.5f;
    r.Width -= 1;
    r.Height -= 1;
    GraphicsPath p;
    RoundPath(p, r, rad);
    Pen pen(c, w);
    gr.DrawPath(&pen, &p);
}
static void Text(Graphics& gr, const std::wstring& s, RectF r, float size, Color c, bool bold = false,
                 StringAlignment h = StringAlignment::StringAlignmentNear, bool pathEllipsis = false,
                 bool wrap = false, StringAlignment v = StringAlignment::StringAlignmentNear) {
    FontFamily ff(L"Segoe UI");
    Font f(&ff, size, bold ? FontStyleBold : FontStyleRegular, UnitPixel);
    StringFormat sf;
    sf.SetAlignment(h);
    sf.SetLineAlignment(v);
    if (!wrap) sf.SetFormatFlags(StringFormatFlagsNoWrap);
    sf.SetTrimming(pathEllipsis ? StringTrimmingEllipsisPath : StringTrimmingEllipsisCharacter);
    SolidBrush b(c);
    gr.DrawString(s.c_str(), -1, &f, r, &sf, &b);
}
static void AddHit(RectF r, int id) { g.hits.push_back({r, id}); }

static void Card(Graphics& gr, RectF r, const wchar_t* title) {
    FillRR(gr, r, 12, cCard);
    StrokeRR(gr, r, 12, cBorder);
    Text(gr, title, RectF(r.X + 18, r.Y + 12, r.Width - 36, 20), 12, cMuted, true);
}

static void Button(Graphics& gr, RectF r, const wchar_t* label, int id, bool enabled = true) {
    bool hot = g.hover == id && enabled;
    FillRR(gr, r, 8, hot ? cBtnHi : cBtn);
    StrokeRR(gr, r, 8, cBorder);
    Text(gr, label, r, 13, enabled ? cText : cMuted, false, StringAlignmentCenter, false, false, StringAlignmentCenter);
    if (enabled) AddHit(r, id);
}

static void PathField(Graphics& gr, RectF r, const std::wstring& value, const wchar_t* placeholder) {
    FillRR(gr, r, 8, cField);
    StrokeRR(gr, r, 8, cBorder);
    RectF t(r.X + 12, r.Y, r.Width - 24, r.Height);
    if (value.empty())
        Text(gr, placeholder, t, 13, cMuted, false, StringAlignmentNear, false, false, StringAlignmentCenter);
    else
        Text(gr, value, t, 13, cText, false, StringAlignmentNear, true, false, StringAlignmentCenter);
}

static void Toggle(Graphics& gr, RectF r, const wchar_t* label, const wchar_t* sub, bool on, int id) {
    bool hot = g.hover == id;
    RectF sw(r.GetRight() - 44, r.Y + (r.Height - 22) / 2, 44, 22);
    FillRR(gr, sw, 11, on ? cAccent : cBtn);
    StrokeRR(gr, sw, 11, on ? cAccentHi : cBorder);
    float kx = on ? sw.GetRight() - 20 : sw.X + 2;
    SolidBrush kb(Color(255, 255, 255, 255));
    gr.FillEllipse(&kb, kx, sw.Y + 2, 18.0f, 18.0f);
    Text(gr, label, RectF(r.X, r.Y, r.Width - 56, 20), 13, hot ? cAccentHi : cText);
    Text(gr, sub, RectF(r.X, r.Y + 18, r.Width - 56, 16), 11, cMuted);
    AddHit(r, id);
}

// Background artwork (embedded RCDATA 101), cover-fitted to the hero area, cached per size.
static Bitmap* g_bgSrc = nullptr;
static Bitmap* g_bgCache = nullptr;
static int g_bgW = 0, g_bgH = 0;
static void LoadBackground() {
    HRSRC rs = FindResourceW(nullptr, MAKEINTRESOURCEW(101), RT_RCDATA);
    if (!rs) return;
    HGLOBAL res = LoadResource(nullptr, rs);
    DWORD sz = SizeofResource(nullptr, rs);
    const void* data = res ? LockResource(res) : nullptr;
    if (!data || !sz) return;
    HGLOBAL mem = GlobalAlloc(GMEM_MOVEABLE, sz);
    if (!mem) return;
    void* dst = GlobalLock(mem);
    if (!dst) {
        GlobalFree(mem);
        return;
    }
    memcpy(dst, data, sz);
    GlobalUnlock(mem);
    IStream* st = nullptr;
    if (FAILED(CreateStreamOnHGlobal(mem, TRUE, &st))) {
        GlobalFree(mem);
        return;
    }  // stream owns mem; kept alive for the bitmap
    Bitmap* b = Bitmap::FromStream(st);
    if (b && b->GetLastStatus() == Ok) g_bgSrc = b;
}
static void DrawHero(Graphics& gr, int x, int y, int pw, int ph) {
    if (!g_bgSrc || pw <= 0 || ph <= 0) return;
    if (!g_bgCache || g_bgW != pw || g_bgH != ph) {
        delete g_bgCache;
        g_bgCache = new Bitmap(pw, ph, PixelFormat32bppPARGB);
        Graphics bg(g_bgCache);
        bg.SetInterpolationMode(InterpolationModeHighQualityBicubic);
        float sw = (float)g_bgSrc->GetWidth(), sh = (float)g_bgSrc->GetHeight();
        float s = max((float)pw / sw, (float)ph / sh);
        float dw = sw * s, dh = sh * s;
        bg.DrawImage(g_bgSrc, RectF((pw - dw) / 2, (ph - dh) / 2, dw, dh), 0, 0, sw, sh, UnitPixel);
        g_bgW = pw;
        g_bgH = ph;
    }
    gr.DrawImage(g_bgCache, x, y, pw, ph);
}

static const float kBar = 56;  // top bar height

static void PlayButton(Graphics& gr, RectF r, const wchar_t* label, bool enabled) {
    bool hot = enabled && g.hover == ID_LAUNCH;
    Color c = !enabled ? Color(255, 38, 70, 52) : hot ? Color(255, 45, 212, 108) : Color(255, 34, 197, 94);
    FillRR(gr, r, 9, c);
    Text(gr, label, r, 14, enabled ? Color(255, 11, 13, 20) : cMuted, true, StringAlignmentCenter, false, false,
         StringAlignmentCenter);
    if (enabled) AddHit(r, ID_LAUNCH);
}

static std::wstring FirstProblem() {
    for (auto& c : g.checks)
        if (c.level == L_FAIL) return c.text;
    return L"";
}

static void PaintPlay(Graphics& gr, int pw, int ph) {
    // Hero artwork, then a fade into the window colour where the controls sit.
    DrawHero(gr, 0, (int)(kBar * g.scale), pw, ph - (int)(kBar * g.scale));
    gr.ResetTransform();
    gr.ScaleTransform(g.scale, g.scale);
    float fadeTop = kH - 320, fadeBot = kH - 150;
    gr.SetSmoothingMode(SmoothingModeNone);
    LinearGradientBrush fade(RectF(0, fadeTop, (REAL)kW, fadeBot - fadeTop), Color(0, 11, 13, 20), Color(255, 11, 13, 20),
                             LinearGradientModeVertical);
    fade.SetWrapMode(WrapModeTileFlipXY);
    gr.FillRectangle(&fade, 0.0f, fadeTop + 1, (REAL)kW, fadeBot - fadeTop);
    SolidBrush solid(cBg);
    gr.FillRectangle(&solid, 0.0f, fadeBot, (REAL)kW, kH - fadeBot + 1);
    gr.SetSmoothingMode(SmoothingModeAntiAlias);

    const float m = 32;
    Text(gr, L"MLB 16", RectF(m, kH - 140, 500, 56), 44, Color(255, 255, 255, 255), true);
    std::wstring resText = g.fullscreen
                               ? std::wstring(kResDesc[g.resIdx]) + L" Fullscreen"
                               : (g.resIdx == g.outResIdx
                                      ? std::wstring(kResDesc[g.resIdx])
                                      : L"Render " + std::wstring(kResLabel[g.resIdx]) + L" \u2192 Output " +
                                            kResLabel[g.outResIdx]);
    std::wstring sub = L"The Show \u2022 " + std::wstring(kTitleId) + L" \u2022 D3D12 \u2022 " +
                       resText + L" \u2022 VSync " +
                       ((g.vsync && !g.unlockFps) ? L"On" : L"Off") +
                       (g.unlockFps ? L" \u2022 Unlocked" : L"") +
                       L" \u2022 Aniso " + kAnisoLabel[g.anisoIdx] +
                       (g.msaaIdx > 0 ? (L" \u2022 MSAA " + std::wstring(kMsaaLabel[g.msaaIdx])) : L"") +
                       (g.smaa ? L" \u2022 SMAA" : L"");
    Text(gr, sub, RectF(m, kH - 80, 680, 20), 12.5f, cMuted);

    Level lv = g.ready ? L_OK : L_FAIL;
    std::wstring st = g.ready ? L"Ready to play \u2014 installation verified." : FirstProblem();
    if (!g.message.empty() && !g.messageInSettings) {
        st = g.message;
        lv = g.messageLevel;
    }
    Color col = lv == L_FAIL ? cFail : lv == L_WARN ? cWarn : cOk;
    Text(gr, st, RectF(m, kH - 58, 600, 46), 12, col, true, StringAlignmentNear, false, true);

    float by = kH - 86;
    PlayButton(gr, RectF(kW - m - 196, by, 196, 46), g.running ? L"RUNNING..." : L"PLAY", g.ready && !g.running);
    Button(gr, RectF(kW - m - 196 - 138, by, 128, 46), L"Game Folder...", ID_DIR);
    Button(gr, RectF(kW - m - 196 - 138 - 118, by, 108, 46), L"Game ISO...", ID_ISO);
    if (g.haveLog && g.messageLevel == L_FAIL && !g.running) {
        RectF lr(kW - m - 196, by - 26, 196, 20);
        Text(gr, L"View log", lr, 12, g.hover == ID_LOG ? cAccentHi : cAccent, true, StringAlignmentFar);
        AddHit(lr, ID_LOG);
    }
}

static void PaintSettings(Graphics& gr) {
    const float m = 32, top = kBar + 24;
    const float lw = 540, rx = m + lw + 20, rw = kW - m - rx;

    // Game installation
    RectF c1(m, top, lw, 196);
    Card(gr, c1, L"GAME INSTALLATION");
    float cy = c1.Y + 40;
    PathField(gr, RectF(m + 18, cy, lw - 36, 36), g.source, L"No ISO or game folder selected");
    cy += 46;
    float bw = (lw - 36 - 10) / 2;
    Button(gr, RectF(m + 18, cy, bw, 34), L"Select ISO\u2026", ID_ISO);
    Button(gr, RectF(m + 28 + bw, cy, bw, 34), L"Select Folder\u2026", ID_DIR);
    cy += 46;
    Text(gr, L"DECRYPTED EBOOT.ELF", RectF(m + 18, cy, 200, 14), 10.5f, cMuted, true);
    if (!g.elfOverride.empty()) Button(gr, RectF(m + lw - 18 - 56, cy - 3, 56, 20), L"Auto", ID_ELF_AUTO);
    cy += 17;
    PathField(gr, RectF(m + 18, cy, lw - 36 - 90, 32), g.elf, L"Not found");
    Button(gr, RectF(m + lw - 18 - 80, cy, 80, 32), L"Browse\u2026", ID_ELF);

    // Status
    RectF c2(m, c1.GetBottom() + 12, lw, 44 + 24 * 5 + 50);
    Card(gr, c2, L"INSTALLATION STATUS");
    {
        const wchar_t* label = g.ready ? L"Ready" : L"Not ready";
        Color col = g.ready ? cOk : cFail;
        RectF badge(c2.GetRight() - 18 - 82, c2.Y + 10, 82, 22);
        FillRR(gr, badge, 11, Color(40, col.GetR(), col.GetG(), col.GetB()));
        StrokeRR(gr, badge, 11, Color(120, col.GetR(), col.GetG(), col.GetB()));
        Text(gr, label, badge, 12, col, true, StringAlignmentCenter, false, false, StringAlignmentCenter);
    }
    float ly = c2.Y + 44;
    int shown = (int)min<size_t>(g.checks.size(), 5);
    for (int i = 0; i < shown; i++) {
        const Check& c = g.checks[i];
        Color col = c.level == L_OK ? cOk : c.level == L_WARN ? cWarn : cFail;
        SolidBrush db(col);
        gr.FillEllipse(&db, m + 20, ly + 6, 9.0f, 9.0f);
        Text(gr, c.text, RectF(m + 38, ly, lw - 56, 22), 12.5f, c.level == L_FAIL ? cText : cMuted, false,
             StringAlignmentNear, c.level != L_FAIL && c.text.size() > 60, false, StringAlignmentCenter);
        ly += 24;
    }

    if (!g.message.empty() && g.messageInSettings) {
        Color mc = g.messageLevel == L_FAIL ? cFail : g.messageLevel == L_WARN ? cWarn : cOk;
        Text(gr, g.message, RectF(m, c2.GetBottom() + 10, lw, 60), 12, mc, true, StringAlignmentNear, false, true);
    }

    if (g.isIso) {
        float by = c2.GetBottom() - 42;
        Button(gr, RectF(m + 18, by, 250, 30), g.extracting ? L"Extracting..." : L"Extract EBOOT.BIN from ISO", ID_EXTRACT, !g.extracting);
        Button(gr, RectF(m + 278, by, 150, 30), L"Open prepared folder", ID_OPENPREP);
    }

    // Graphics
    RectF c3(rx, top, rw, 358);
    Card(gr, c3, L"GRAPHICS");
    Text(gr, L"Direct3D 12", RectF(rx + 18, c3.Y + 12, rw - 36, 20), 12, cMuted, false, StringAlignmentFar);
    float gy = c3.Y + 40;
    Toggle(gr, RectF(rx + 18, gy, rw - 36, 36), L"VSync", L"Off presents without waiting for the display", g.vsync, ID_VSYNC);
    gy += 38;
    Toggle(gr, RectF(rx + 18, gy, rw - 36, 36), L"Unlock FPS", L"Removes the 60 FPS cap (disables VSync)", g.unlockFps, ID_UNLOCK_FPS);
    gy += 38;
    Toggle(gr, RectF(rx + 18, gy, rw - 36, 36), L"Fullscreen", L"Borderless fullscreen on the current display", g.fullscreen, ID_FULLSCREEN);
    gy += 38;
    Text(gr, L"Render resolution", RectF(rx + 18, gy, 130, 20), 13, cText);
    Text(gr, kResDesc[g.resIdx], RectF(rx + 18, gy + 18, 130, 16), 11, cMuted);
    {
        float sw = 44, gap = 4, total = 5 * sw + 4 * gap;
        float x = rx + rw - 18 - total;
        for (int i = 0; i < 5; i++) {
            RectF r(x + i * (sw + gap), gy + 4, sw, 28);
            bool sel = g.resIdx == i;
            bool hot = g.hover == ID_RES0 + i;
            FillRR(gr, r, 7, sel ? cAccent : hot ? cBtnHi : cBtn);
            StrokeRR(gr, r, 7, sel ? cAccentHi : cBorder);
            Text(gr, kResLabel[i], r, 12, cText, sel, StringAlignmentCenter, false, false,
                 StringAlignmentCenter);
            AddHit(r, ID_RES0 + i);
        }
    }
    gy += 42;
    Text(gr, L"Output resolution", RectF(rx + 18, gy, 145, 20), 13, cText);
    Text(gr, g.fullscreen ? L"Display native (Fullscreen)" : kResDesc[g.outResIdx], RectF(rx + 18, gy + 18, 150, 16), 11, cMuted);
    {
        float sw = 44, gap = 4, total = 5 * sw + 4 * gap;
        float x = rx + rw - 18 - total;
        for (int i = 0; i < 5; i++) {
            RectF r(x + i * (sw + gap), gy + 4, sw, 28);
            bool sel = g.outResIdx == i;
            bool hot = g.hover == ID_OUTRES0 + i;
            FillRR(gr, r, 7, sel ? cAccent : hot ? cBtnHi : cBtn);
            StrokeRR(gr, r, 7, sel ? cAccentHi : cBorder);
            Text(gr, kResLabel[i], r, 12, cText, sel, StringAlignmentCenter, false, false,
                 StringAlignmentCenter);
            AddHit(r, ID_OUTRES0 + i);
        }
    }
    gy += 42;
    Text(gr, L"Anisotropic filtering", RectF(rx + 18, gy + 4, 160, 20), 13, cText);
    {
        float sw = 40, gap = 4, total = 5 * sw + 4 * gap;
        float x = rx + rw - 18 - total;
        for (int i = 0; i < 5; i++) {
            RectF r(x + i * (sw + gap), gy, sw, 28);
            bool sel = g.anisoIdx == i;
            bool hot = g.hover == ID_ANISO0 + i;
            FillRR(gr, r, 7, sel ? cAccent : hot ? cBtnHi : cBtn);
            StrokeRR(gr, r, 7, sel ? cAccentHi : cBorder);
            Text(gr, kAnisoLabel[i], r, 12, cText, sel, StringAlignmentCenter, false, false, StringAlignmentCenter);
            AddHit(r, ID_ANISO0 + i);
        }
    }
    gy += 38;
    Text(gr, L"MSAA (3D scene)", RectF(rx + 18, gy + 4, 160, 20), 13, cText);
    {
        float sw = 44, gap = 4, total = 3 * sw + 2 * gap;
        float x = rx + rw - 18 - total;
        for (int i = 0; i < 3; i++) {
            RectF r(x + i * (sw + gap), gy, sw, 28);
            bool sel = g.msaaIdx == i;
            bool hot = g.hover == ID_MSAA0 + i;
            FillRR(gr, r, 7, sel ? cAccent : hot ? cBtnHi : cBtn);
            StrokeRR(gr, r, 7, sel ? cAccentHi : cBorder);
            Text(gr, kMsaaLabel[i], r, 12, cText, sel, StringAlignmentCenter, false, false, StringAlignmentCenter);
            AddHit(r, ID_MSAA0 + i);
        }
    }
    gy += 38;
    Toggle(gr, RectF(rx + 18, gy, rw - 36, 36), L"SMAA", L"Post-processing edge smoothing", g.smaa, ID_SMAA);

    // About / build
    RectF c4(rx, c3.GetBottom() + 12, rw, 128);
    Card(gr, c4, L"BUILD INFORMATION");
    std::wstring rt = L"Not found";
    if (!g.runtimeExe.empty()) {
        rt = L"MLB16Recomp.exe";
        if (!g.runtimeVersion.empty()) rt += L"  \u2022  " + g.runtimeVersion;
        WIN32_FILE_ATTRIBUTE_DATA d;
        SYSTEMTIME s0, lt;
        if (GetFileAttributesExW(g.runtimeExe.c_str(), GetFileExInfoStandard, &d) &&
            FileTimeToSystemTime(&d.ftLastWriteTime, &s0) && SystemTimeToTzSpecificLocalTime(nullptr, &s0, &lt)) {
            wchar_t b[40];
            swprintf_s(b, L"  \u2022  built %04d-%02d-%02d", lt.wYear, lt.wMonth, lt.wDay);
            rt += b;
        }
    }
    float iy = c4.Y + 40;
    Text(gr, L"Launcher", RectF(rx + 18, iy, 90, 18), 12, cMuted);
    Text(gr, kLauncherVersion, RectF(rx + 110, iy, rw - 128, 18), 12, cText);
    iy += 24;
    Text(gr, L"Runtime", RectF(rx + 18, iy, 90, 18), 12, cMuted);
    Text(gr, rt, RectF(rx + 110, iy, rw - 128, 18), 12, cText);
    iy += 24;
    Text(gr, L"Settings", RectF(rx + 18, iy, 90, 18), 12, cMuted);
    Text(gr, L"%APPDATA%\\MLB16Launcher", RectF(rx + 110, iy, rw - 128, 18), 12, cText);
}

static void Paint(HDC dc, int pw, int ph) {
    Graphics gr(dc);
    gr.SetSmoothingMode(SmoothingModeAntiAlias);
    gr.SetTextRenderingHint(TextRenderingHintClearTypeGridFit);
    gr.SetPageUnit(UnitPixel);
    SolidBrush bg(cBg);
    gr.FillRectangle(&bg, 0, 0, pw, ph);
    gr.ScaleTransform(g.scale, g.scale);
    g.hits.clear();

    if (g.tab == 0) PaintPlay(gr, pw, ph);
    else PaintSettings(gr);

    // Top bar
    SolidBrush bar(cBar);
    gr.FillRectangle(&bar, 0.0f, 0.0f, (REAL)kW, kBar);
    Pen sep(cBorder, 1);
    gr.DrawLine(&sep, 0.0f, kBar - 0.5f, (REAL)kW, kBar - 0.5f);
    Text(gr, L"MLB 16", RectF(32, 9, 200, 22), 16, cText, true);
    Text(gr, L"RECOMP LAUNCHER", RectF(32, 30, 200, 16), 11, Color(255, 245, 158, 11), false);
    const wchar_t* tabs[2] = {L"Play", L"Settings"};
    float tx = 248;
    for (int i = 0; i < 2; i++) {
        RectF r(tx, 0, 96, kBar);
        bool act = g.tab == i, hot = g.hover == ID_TAB_PLAY + i;
        Text(gr, tabs[i], r, 13, act || hot ? cText : cMuted, true, StringAlignmentCenter, false, false,
             StringAlignmentCenter);
        if (act) {
            SolidBrush ul(Color(255, 59, 100, 246));
            gr.FillRectangle(&ul, r.X + 12, kBar - 3, r.Width - 24, 3.0f);
        }
        AddHit(r, ID_TAB_PLAY + i);
        tx += 110;
    }
}

// ---------------------------------------------------------------------------
// Window
// ---------------------------------------------------------------------------
static int HitTest(int px, int py) {
    float x = px / g.scale, y = py / g.scale;
    for (auto& h : g.hits)
        if (h.r.Contains(x, y)) return h.id;
    return ID_NONE;
}

static void OnClick(int id) {
    static const COMDLG_FILTERSPEC isoF[] = {{L"PS3 ISO image (*.iso)", L"*.iso"}, {L"All files", L"*.*"}};
    static const COMDLG_FILTERSPEC elfF[] = {{L"PS3 ELF executable (*.elf)", L"*.elf"}, {L"All files", L"*.*"}};
    std::wstring p;
    switch (id) {
        case ID_ISO:
            if (PickPath(g.hwnd, false, L"Select your MLB 16 PS3 ISO", isoF, 2, p)) SetSource(p);
            break;
        case ID_DIR:
            if (PickPath(g.hwnd, true, L"Select the extracted game folder (contains PS3_GAME)", nullptr, 0, p)) SetSource(p);
            break;
        case ID_ELF:
            if (PickPath(g.hwnd, false, L"Select the decrypted EBOOT.ELF", elfF, 2, p)) {
                g.elfOverride = p;
                SaveSettings();
                Validate();
            }
            break;
        case ID_ELF_AUTO:
            g.elfOverride.clear();
            SaveSettings();
            Validate();
            break;
        case ID_VSYNC:
            g.vsync = !g.vsync;
            SaveSettings();
            break;
        case ID_UNLOCK_FPS:
            g.unlockFps = !g.unlockFps;
            SaveSettings();
            break;
        case ID_FULLSCREEN:
            g.fullscreen = !g.fullscreen;
            SaveSettings();
            break;
        case ID_SMAA:
            g.smaa = !g.smaa;
            SaveSettings();
            break;
        case ID_TAB_PLAY:
        case ID_TAB_SET:
            g.tab = id - ID_TAB_PLAY;
            break;
        case ID_EXTRACT:
            StartExtract();
            break;
        case ID_OPENPREP:
            ShellExecuteW(g.hwnd, L"open", PreparedDir().c_str(), nullptr, nullptr, SW_SHOWNORMAL);
            break;
        case ID_LAUNCH:
            Launch();
            break;
        case ID_LOG:
            ShellExecuteW(g.hwnd, L"open", LogFile().c_str(), nullptr, nullptr, SW_SHOWNORMAL);
            break;
        default:
            if (id >= ID_RES0 && id < ID_RES0 + 5) {
                g.resIdx = id - ID_RES0;
                SaveSettings();
            } else if (id >= ID_OUTRES0 && id < ID_OUTRES0 + 5) {
                g.outResIdx = id - ID_OUTRES0;
                SaveSettings();
            } else if (id >= ID_ANISO0 && id < ID_ANISO0 + 5) {
                g.anisoIdx = id - ID_ANISO0;
                SaveSettings();
            } else if (id >= ID_MSAA0 && id < ID_MSAA0 + 3) {
                g.msaaIdx = id - ID_MSAA0;
                SaveSettings();
            }
    }
    InvalidateRect(g.hwnd, nullptr, FALSE);
}

static void ApplyDpi(HWND hwnd) {
    UINT dpi = GetDpiForWindow(hwnd);
    g.scale = dpi / 96.0f;
}

static LRESULT CALLBACK WndProc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp) {
    switch (msg) {
        case WM_ERASEBKGND:
            return 1;
        case WM_PAINT: {
            PAINTSTRUCT ps;
            HDC dc = BeginPaint(hwnd, &ps);
            RECT rc;
            GetClientRect(hwnd, &rc);
            int w = rc.right, h = rc.bottom;
            HDC mem = CreateCompatibleDC(dc);
            HBITMAP bmp = CreateCompatibleBitmap(dc, w, h);
            HGDIOBJ old = SelectObject(mem, bmp);
            Paint(mem, w, h);
            BitBlt(dc, 0, 0, w, h, mem, 0, 0, SRCCOPY);
            SelectObject(mem, old);
            DeleteObject(bmp);
            DeleteDC(mem);
            EndPaint(hwnd, &ps);
            return 0;
        }
        case WM_MOUSEMOVE: {
            int id = HitTest(GET_X_LPARAM(lp), GET_Y_LPARAM(lp));
            if (id != g.hover) {
                g.hover = id;
                InvalidateRect(hwnd, nullptr, FALSE);
                TRACKMOUSEEVENT t = {sizeof(t), TME_LEAVE, hwnd, 0};
                TrackMouseEvent(&t);
            }
            return 0;
        }
        case WM_MOUSELEAVE:
            g.hover = ID_NONE;
            InvalidateRect(hwnd, nullptr, FALSE);
            return 0;
        case WM_SETCURSOR:
            if (LOWORD(lp) == HTCLIENT) {
                SetCursor(LoadCursor(nullptr, g.hover != ID_NONE ? IDC_HAND : IDC_ARROW));
                return TRUE;
            }
            break;
        case WM_LBUTTONUP: {
            int id = HitTest(GET_X_LPARAM(lp), GET_Y_LPARAM(lp));
            if (id != ID_NONE) OnClick(id);
            return 0;
        }
        case WM_KEYDOWN:
            if (wp == VK_RETURN && g.ready && !g.running) Launch();
            return 0;
        case WM_DROPFILES: {
            wchar_t path[MAX_PATH * 2];
            if (DragQueryFileW((HDROP)wp, 0, path, (UINT)_countof(path))) SetSource(path);
            DragFinish((HDROP)wp);
            InvalidateRect(hwnd, nullptr, FALSE);
            return 0;
        }
        case WM_EXTRACT_DONE:
            OnExtractDone((DWORD)wp);
            return 0;
        case WM_ACTIVATEAPP:
            if (wp && !g.running) {  // pick up a freshly decrypted EBOOT.elf without a manual refresh
                Validate();
                InvalidateRect(hwnd, nullptr, FALSE);
            }
            return 0;
        case WM_GAME_EXIT:
            OnGameExit((DWORD)wp);
            return 0;
        case WM_DPICHANGED: {
            g.scale = HIWORD(wp) / 96.0f;
            RECT* r = (RECT*)lp;
            SetWindowPos(hwnd, nullptr, r->left, r->top, r->right - r->left, r->bottom - r->top, SWP_NOZORDER | SWP_NOACTIVATE);
            InvalidateRect(hwnd, nullptr, FALSE);
            return 0;
        }
        case WM_DESTROY:
            SaveSettings();
            PostQuitMessage(0);
            return 0;
    }
    return DefWindowProcW(hwnd, msg, wp, lp);
}

int WINAPI wWinMain(HINSTANCE hInst, HINSTANCE, PWSTR, int show) {
    {   // Self-invoked helper mode (no UI).
        int argc = 0;
        LPWSTR* argv = CommandLineToArgvW(GetCommandLineW(), &argc);
        if (argv && argc == 5 && wcscmp(argv[1], L"--extract-eboot") == 0)
            return ExtractEbootMain(argv[2], wcscmp(argv[3], L"-") == 0 ? L"" : argv[3], argv[4]);
    }
    WSADATA wsa = {};
    WSAStartup(MAKEWORD(2, 2), &wsa);
    SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
    CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED);
    GdiplusStartupInput gsi;
    ULONG_PTR token;
    GdiplusStartup(&token, &gsi, nullptr);

    // Single instance: bring the existing window forward.
    HANDLE mutex = CreateMutexW(nullptr, TRUE, L"MLB16RecompLauncher.SingleInstance");
    if (GetLastError() == ERROR_ALREADY_EXISTS) {
        if (HWND other = FindWindowW(L"MLB16RecompLauncher", nullptr)) SetForegroundWindow(other);
        return 0;
    }

    LoadSettings();
    LoadBackground();
    Validate();

    WNDCLASSEXW wc = {sizeof(wc)};
    wc.lpfnWndProc = WndProc;
    wc.hInstance = hInst;
    wc.hCursor = LoadCursor(nullptr, IDC_ARROW);
    wc.hbrBackground = nullptr;
    wc.lpszClassName = L"MLB16RecompLauncher";
    wc.hIcon = LoadIcon(hInst, MAKEINTRESOURCE(1));
    wc.hIconSm = wc.hIcon;
    RegisterClassExW(&wc);

    HWND hwnd = CreateWindowExW(WS_EX_ACCEPTFILES, wc.lpszClassName, L"MLB 16 Recomp Launcher",
                                WS_OVERLAPPED | WS_CAPTION | WS_SYSMENU | WS_MINIMIZEBOX, CW_USEDEFAULT, CW_USEDEFAULT,
                                100, 100, nullptr, nullptr, hInst, nullptr);
    g.hwnd = hwnd;
    ApplyDpi(hwnd);
    {   // Shrink to fit small work areas (e.g. 1080p at 150% scaling).
        RECT wa0;
        SystemParametersInfoW(SPI_GETWORKAREA, 0, &wa0, 0);
        float fit = (float)(wa0.bottom - wa0.top - 60) / kH;
        if (g.scale > fit) g.scale = fit;
    }
    BOOL dark = TRUE;
    DwmSetWindowAttribute(hwnd, 20 /*DWMWA_USE_IMMERSIVE_DARK_MODE*/, &dark, sizeof(dark));
    COLORREF cap = RGB(15, 18, 28);
    DwmSetWindowAttribute(hwnd, 35 /*DWMWA_CAPTION_COLOR*/, &cap, sizeof(cap));

    RECT r = {0, 0, (LONG)(kW * g.scale), (LONG)(kH * g.scale)};
    AdjustWindowRectExForDpi(&r, WS_OVERLAPPED | WS_CAPTION | WS_SYSMENU | WS_MINIMIZEBOX, FALSE, WS_EX_ACCEPTFILES,
                             GetDpiForWindow(hwnd));
    int ww = r.right - r.left, wh = r.bottom - r.top;
    RECT wa;
    SystemParametersInfoW(SPI_GETWORKAREA, 0, &wa, 0);
    SetWindowPos(hwnd, nullptr, wa.left + ((wa.right - wa.left) - ww) / 2, max<LONG>(wa.top, wa.top + ((wa.bottom - wa.top) - wh) / 2),
                 ww, wh, SWP_NOZORDER);
    ShowWindow(hwnd, show);

    MSG m;
    while (GetMessageW(&m, nullptr, 0, 0) > 0) {
        TranslateMessage(&m);
        DispatchMessageW(&m);
    }
    GdiplusShutdown(token);
    WSACleanup();
    if (mutex) CloseHandle(mutex);
    return (int)m.wParam;
}
