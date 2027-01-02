#ifdef _WIN32

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <algorithm>
using std::max;
using std::min;
#include <windows.h>
#include <windowsx.h>
#include <shellapi.h>
#include <shobjidl.h>
#include <dwmapi.h>
#include <objidl.h>
#include <gdiplus.h>

#include "savedata_picker_win32.h"
#include "ps3_psf.h"
#include "cellPad.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <string>
#include <vector>

using namespace Gdiplus;

namespace {

// ---------------------------------------------------------------------------
// Palette (aligned with launcher/main.cpp)
// ---------------------------------------------------------------------------
const Color cBg(255, 11, 13, 20);
const Color cBar(255, 15, 18, 28);
const Color cCard(255, 21, 25, 38);
const Color cCardHover(255, 27, 33, 51);
const Color cCardSel(255, 27, 37, 66);
const Color cBorder(255, 36, 42, 62);
const Color cBorderHover(255, 52, 64, 98);
const Color cDetailBg(255, 17, 21, 33);
const Color cText(255, 243, 245, 249);
const Color cMuted(255, 156, 165, 185);
const Color cMutedDim(255, 114, 124, 148);
const Color cAccent(255, 59, 100, 246);
const Color cAccentHi(255, 96, 140, 250);
const Color cAccentTint(48, 59, 100, 246);
const Color cAccentTintHi(74, 59, 100, 246);
const Color cDanger(255, 220, 38, 38);
const Color cDangerHi(255, 239, 68, 68);
const Color cOk(255, 34, 197, 94);
const Color cOkTint(38, 34, 197, 94);
const Color cOkBorder(120, 34, 197, 94);
const Color cWarn(255, 251, 191, 36);
const Color cWarnTint(38, 251, 191, 36);
const Color cWarnBorder(120, 251, 191, 36);
const Color cBtn(255, 30, 35, 52);
const Color cBtnHi(255, 42, 49, 73);
const Color cBtnDisabled(255, 24, 28, 42);
const Color cScrollTrack(255, 17, 21, 33);
const Color cScrollThumb(255, 56, 66, 94);
const Color cScrollThumbHi(255, 82, 96, 134);

constexpr const wchar_t* kPickerClassName = L"MLB16SaveDataPickerWndV2";

constexpr float kLogicalW = 740.0f;
constexpr float kLogicalH = 540.0f;
constexpr float kPadX = 22.0f;
constexpr float kHeaderH = 72.0f;
constexpr float kBannerH = 34.0f;
constexpr float kBannerGap = 10.0f;
constexpr float kDetailsH = 60.0f;
constexpr float kFooterH = 62.0f;
constexpr float kCardGap = 8.0f;
constexpr float kNewCardH = 72.0f;
constexpr float kSaveCardH = 78.0f;
constexpr float kThumbW = 96.0f;
constexpr float kThumbH = 54.0f;
constexpr float kScrollW = 8.0f;

enum HitId {
    HIT_NONE = 0,
    HIT_IMPORT = 1,
    HIT_OPEN_FOLDER = 2,
    HIT_PRIMARY = 3,
    HIT_CANCEL = 4,
    HIT_SCROLL_TRACK = 5,
    HIT_EMPTY_IMPORT = 6,
    HIT_ROW_BASE = 1000,
};

struct HitRect {
    RectF r;
    int id;
};

struct PendingBanner {
    bool active = false;
    bool is_warning = false;
    std::string select_dir;
    std::wstring message;
};

PendingBanner g_pending_banner;

struct PickerState {
    int mode = 0; // 0 = load, 1 = save, 2 = delete
    const char* save_root = nullptr;
    const char* prefix = nullptr;
    const CellSaveDataPickerItem* items = nullptr;
    u32 item_count = 0;
    const char* new_dir_name = nullptr;
    const char* new_title = nullptr;
    char* out_selected_dir = nullptr;
    int* out_refresh_requested = nullptr;

    bool has_new_row = false;
    int total_rows = 0;
    int sel_row = -1;
    int hover_id = HIT_NONE;
    bool tracking_mouse = false;
    bool done = false;
    int result = 0; // >0 selected, 0 cancelled

    // Scroll & drag state (in logical DIPs)
    float scroll_y = 0.0f;
    float max_scroll = 0.0f;
    RectF list_viewport = RectF(0, 0, 0, 0);
    RectF scroll_track = RectF(0, 0, 0, 0);
    RectF scroll_thumb = RectF(0, 0, 0, 0);
    bool dragging_scroll = false;
    float drag_offset_y = 0.0f;

    // Inline status banner
    std::wstring banner_text;
    bool banner_is_warning = false;

    // Cached in-memory thumbnails (indices match items[0..item_count-1])
    std::vector<Bitmap*> thumbs;

    // Hit targets (in client physical pixels)
    std::vector<HitRect> hits;

    // Controller navigation state
    u16 pad_prev_buttons = 0;
    u16 pad_wait_release = 0;
    int pad_nav_dir = 0;
    ULONGLONG pad_nav_next_ms = 0;
    int pad_pending_action = 0; // 0 = none, 1 = accept, 2 = cancel
    bool pad_timer_active = false;

    float scale = 1.0f;
    HWND hwnd = nullptr;
};

constexpr UINT_PTR kPadTimerId = 1;
constexpr UINT kPadPollMs = 16;
constexpr ULONGLONG kPadRepeatDelayMs = 350;
constexpr ULONGLONG kPadRepeatRateMs = 110;
constexpr u8 kStickUpThresh = 72;
constexpr u8 kStickDownThresh = 184;
enum PadAction { PAD_ACT_NONE = 0, PAD_ACT_ACCEPT = 1, PAD_ACT_CANCEL = 2 };

// ---------------------------------------------------------------------------
// GDI+ & DPI bootstrap
// ---------------------------------------------------------------------------
void ensure_gdiplus_started()
{
    static ULONG_PTR s_gdip_token = 0;
    if (s_gdip_token == 0) {
        GdiplusStartupInput gsi;
        GdiplusStartup(&s_gdip_token, &gsi, nullptr);
    }
}

using GetDpiForWindowFn = UINT(WINAPI*)(HWND);

float get_monitor_dpi_scale(POINT pt)
{
    HMONITOR mon = MonitorFromPoint(pt, MONITOR_DEFAULTTOPRIMARY);
    HMODULE shcore = LoadLibraryA("shcore.dll");
    if (shcore) {
        using GetDpiForMonitorFn = HRESULT(WINAPI*)(HMONITOR, int, UINT*, UINT*);
        auto fn = (GetDpiForMonitorFn)GetProcAddress(shcore, "GetDpiForMonitor");
        UINT dx = 96, dy = 96;
        if (fn && SUCCEEDED(fn(mon, 0 /*MDT_EFFECTIVE_DPI*/, &dx, &dy)) && dx > 0) {
            FreeLibrary(shcore);
            return (float)dx / 96.0f;
        }
        FreeLibrary(shcore);
    }
    HDC hdc = GetDC(nullptr);
    float s = 1.0f;
    if (hdc) {
        int dpi = GetDeviceCaps(hdc, LOGPIXELSX);
        if (dpi > 0) s = (float)dpi / 96.0f;
        ReleaseDC(nullptr, hdc);
    }
    return s;
}

float get_window_dpi_scale(HWND hwnd)
{
    static GetDpiForWindowFn s_fn = []() -> GetDpiForWindowFn {
        HMODULE u32 = GetModuleHandleA("user32.dll");
        return u32 ? (GetDpiForWindowFn)GetProcAddress(u32, "GetDpiForWindow") : nullptr;
    }();
    if (s_fn && hwnd) {
        UINT dpi = s_fn(hwnd);
        if (dpi > 0) return (float)dpi / 96.0f;
    }
    RECT rc = {};
    POINT pt = { 0, 0 };
    if (hwnd && GetWindowRect(hwnd, &rc)) {
        pt = { rc.left, rc.top };
    }
    return get_monitor_dpi_scale(pt);
}

void apply_dark_titlebar(HWND hwnd)
{
    BOOL dark = TRUE;
    HRESULT hr = DwmSetWindowAttribute(hwnd, 20 /*DWMWA_USE_IMMERSIVE_DARK_MODE*/, &dark, sizeof(dark));
    if (FAILED(hr)) {
        DwmSetWindowAttribute(hwnd, 19 /*DWMWA_USE_IMMERSIVE_DARK_MODE_BEFORE_20H1*/, &dark, sizeof(dark));
    }
    COLORREF cap = RGB(15, 18, 28);
    DwmSetWindowAttribute(hwnd, 35 /*DWMWA_CAPTION_COLOR*/, &cap, sizeof(cap));
    COLORREF text_col = RGB(243, 245, 249);
    DwmSetWindowAttribute(hwnd, 36 /*DWMWA_TEXT_COLOR*/, &text_col, sizeof(text_col));
}

// ---------------------------------------------------------------------------
// String / Path / File helpers
// ---------------------------------------------------------------------------
std::wstring utf8_to_wide(const char* s)
{
    if (!s || !s[0]) return L"";
    int n = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, s, -1, nullptr, 0);
    if (n <= 0) {
        n = MultiByteToWideChar(CP_ACP, 0, s, -1, nullptr, 0);
        if (n <= 0) return L"";
        std::wstring out((size_t)n - 1, L'\0');
        MultiByteToWideChar(CP_ACP, 0, s, -1, out.data(), n);
        return out;
    }
    std::wstring out((size_t)n - 1, L'\0');
    MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, s, -1, out.data(), n);
    return out;
}

std::string wide_to_utf8(const std::wstring& w)
{
    if (w.empty()) return "";
    int n = WideCharToMultiByte(CP_UTF8, 0, w.c_str(), -1, nullptr, 0, nullptr, nullptr);
    if (n <= 1) return "";
    std::string out((size_t)n - 1, '\0');
    WideCharToMultiByte(CP_UTF8, 0, w.c_str(), -1, out.data(), n, nullptr, nullptr);
    return out;
}

std::wstring format_mtime_friendly(s64 mtime)
{
    if (mtime <= 0) return L"Unknown date";
    time_t t = (time_t)mtime;
    struct tm tm_buf;
    if (localtime_s(&tm_buf, &t) != 0) return L"Unknown date";
    static const wchar_t* kMonths[12] = {
        L"Jan", L"Feb", L"Mar", L"Apr", L"May", L"Jun",
        L"Jul", L"Aug", L"Sep", L"Oct", L"Nov", L"Dec"
    };
    const wchar_t* mon = (tm_buf.tm_mon >= 0 && tm_buf.tm_mon < 12) ? kMonths[tm_buf.tm_mon] : L"---";
    wchar_t buf[64];
    swprintf_s(buf, L"%s %02d, %04d \u2022 %02d:%02d",
               mon, tm_buf.tm_mday, tm_buf.tm_year + 1900,
               tm_buf.tm_hour, tm_buf.tm_min);
    return buf;
}

std::wstring first_line_clean(const char* s)
{
    std::wstring w = utf8_to_wide(s);
    for (wchar_t& ch : w) {
        if (ch == L'\r' || ch == L'\n' || ch == L'\t') ch = L' ';
    }
    while (!w.empty() && w.front() == L' ') w.erase(w.begin());
    while (!w.empty() && w.back() == L' ') w.pop_back();
    std::wstring collapsed;
    collapsed.reserve(w.size());
    bool prev_space = false;
    for (wchar_t ch : w) {
        if (ch == L' ') {
            if (!prev_space) collapsed.push_back(ch);
            prev_space = true;
        } else {
            collapsed.push_back(ch);
            prev_space = false;
        }
    }
    return collapsed;
}

std::wstring clean_multiline(const char* s)
{
    std::wstring w = utf8_to_wide(s);
    std::wstring out;
    out.reserve(w.size());
    for (size_t i = 0; i < w.size(); ++i) {
        if (w[i] == L'\r') continue;
        out.push_back(w[i]);
    }
    while (!out.empty() && (out.back() == L'\n' || out.back() == L' ')) out.pop_back();
    return out;
}

const wchar_t* friendly_category(const char* prefix)
{
    if (!prefix || !prefix[0]) return L"Save Data";
    if (strstr(prefix, "_ROST")) return L"Roster";
    if (strstr(prefix, "_FRAN")) return L"Franchise";
    if (strstr(prefix, "_CARR")) return L"Road to the Show";
    if (strstr(prefix, "_SEAS")) return L"Season";
    if (strstr(prefix, "_SLID")) return L"Sliders";
    if (strstr(prefix, "_CPLY")) return L"Created Player";
    if (strstr(prefix, "_PLYF")) return L"Postseason";
    if (strstr(prefix, "_LOGO")) return L"Logo";
    return L"Save Data";
}

const wchar_t* short_category_code(const char* prefix)
{
    if (!prefix || !prefix[0]) return L"SAVE";
    if (strstr(prefix, "_ROST")) return L"ROST";
    if (strstr(prefix, "_FRAN")) return L"FRAN";
    if (strstr(prefix, "_CARR")) return L"RTTS";
    if (strstr(prefix, "_SEAS")) return L"SEAS";
    if (strstr(prefix, "_SLID")) return L"SLID";
    if (strstr(prefix, "_CPLY")) return L"CPLY";
    if (strstr(prefix, "_PLYF")) return L"PLYF";
    if (strstr(prefix, "_LOGO")) return L"LOGO";
    return L"SAVE";
}

bool is_safe_dirname_str(const char* name)
{
    if (!name || !name[0] || name[0] == '.') return false;
    size_t len = strnlen(name, CELL_SAVEDATA_DIRNAME_SIZE);
    if (!len || len == CELL_SAVEDATA_DIRNAME_SIZE) return false;
    if (strchr(name, '/') || strchr(name, '\\') || strchr(name, ':')) return false;
    if (strcmp(name, ".") == 0 || strcmp(name, "..") == 0) return false;
    return true;
}

void ensure_dir_recursive_w(const std::wstring& path)
{
    if (path.empty()) return;
    std::wstring tmp = path;
    for (wchar_t& ch : tmp) {
        if (ch == L'/') ch = L'\\';
    }
    while (!tmp.empty() && tmp.back() == L'\\') tmp.pop_back();
    for (size_t i = 0; i < tmp.size(); ++i) {
        if (tmp[i] == L'\\' && i > 2) {
            tmp[i] = L'\0';
            CreateDirectoryW(tmp.c_str(), nullptr);
            tmp[i] = L'\\';
        }
    }
    CreateDirectoryW(tmp.c_str(), nullptr);
}

bool file_exists_w(const std::wstring& path)
{
    DWORD attr = GetFileAttributesW(path.c_str());
    return attr != INVALID_FILE_ATTRIBUTES && !(attr & FILE_ATTRIBUTE_DIRECTORY);
}

bool dir_exists_w(const std::wstring& path)
{
    DWORD attr = GetFileAttributesW(path.c_str());
    return attr != INVALID_FILE_ATTRIBUTES && (attr & FILE_ATTRIBUTE_DIRECTORY);
}

std::wstring join_path_w(const std::wstring& a, const std::wstring& b)
{
    if (a.empty()) return b;
    std::wstring out = a;
    if (out.back() != L'\\' && out.back() != L'/') out.push_back(L'\\');
    out += b;
    return out;
}

std::wstring base_name_w(const std::wstring& path)
{
    std::wstring p = path;
    while (!p.empty() && (p.back() == L'\\' || p.back() == L'/')) p.pop_back();
    size_t pos = p.find_last_of(L"\\/");
    return (pos == std::wstring::npos) ? p : p.substr(pos + 1);
}

bool read_file_bytes_w(const std::wstring& path, std::vector<uint8_t>& out, size_t max_bytes)
{
    out.clear();
    HANDLE h = CreateFileW(path.c_str(), GENERIC_READ, FILE_SHARE_READ, nullptr,
                           OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (h == INVALID_HANDLE_VALUE) return false;
    LARGE_INTEGER sz = {};
    if (!GetFileSizeEx(h, &sz) || sz.QuadPart <= 0 || (uint64_t)sz.QuadPart > max_bytes) {
        CloseHandle(h);
        return false;
    }
    out.resize((size_t)sz.QuadPart);
    DWORD got = 0;
    BOOL ok = ReadFile(h, out.data(), (DWORD)out.size(), &got, nullptr);
    CloseHandle(h);
    return ok && got == (DWORD)out.size();
}

// Load PNG into an owned in-memory GDI+ Bitmap so ICON0.PNG is never locked on disk.
Bitmap* load_thumbnail_unlocked(const std::wstring& path)
{
    std::vector<uint8_t> bytes;
    if (!read_file_bytes_w(path, bytes, 4u * 1024u * 1024u)) return nullptr;

    HGLOBAL hMem = GlobalAlloc(GMEM_MOVEABLE, bytes.size());
    if (!hMem) return nullptr;
    void* dst = GlobalLock(hMem);
    if (!dst) {
        GlobalFree(hMem);
        return nullptr;
    }
    memcpy(dst, bytes.data(), bytes.size());
    GlobalUnlock(hMem);

    IStream* stream = nullptr;
    if (FAILED(CreateStreamOnHGlobal(hMem, TRUE, &stream)) || !stream) {
        GlobalFree(hMem);
        return nullptr;
    }

    Bitmap* decoded = Bitmap::FromStream(stream);
    Bitmap* owned = nullptr;
    if (decoded && decoded->GetLastStatus() == Ok &&
        decoded->GetWidth() > 0 && decoded->GetHeight() > 0) {
        owned = new Bitmap(decoded->GetWidth(), decoded->GetHeight(), PixelFormat32bppARGB);
        if (owned->GetLastStatus() == Ok) {
            Graphics g(owned);
            g.SetCompositingMode(CompositingModeSourceCopy);
            g.DrawImage(decoded, 0, 0, (INT)decoded->GetWidth(), (INT)decoded->GetHeight());
        } else {
            delete owned;
            owned = nullptr;
        }
    }
    delete decoded;
    stream->Release();
    return owned;
}

void free_thumbnails(PickerState* st)
{
    for (Bitmap* bmp : st->thumbs) delete bmp;
    st->thumbs.clear();
}

void load_all_thumbnails(PickerState* st)
{
    free_thumbnails(st);
    st->thumbs.assign(st->item_count, nullptr);
    if (!st->save_root || !st->save_root[0]) return;
    std::wstring root_w = utf8_to_wide(st->save_root);
    for (u32 i = 0; i < st->item_count; ++i) {
        std::wstring icon_path = join_path_w(join_path_w(root_w, utf8_to_wide(st->items[i].dirName)), L"ICON0.PNG");
        if (file_exists_w(icon_path)) {
            st->thumbs[i] = load_thumbnail_unlocked(icon_path);
        }
    }
}

bool pick_folder_dialog_w(HWND owner, const wchar_t* title, std::wstring& out_path)
{
    out_path.clear();
    HRESULT hr_co = CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED | COINIT_DISABLE_OLE1DDE);
    bool should_uninit = SUCCEEDED(hr_co);

    IFileOpenDialog* dlg = nullptr;
    HRESULT hr = CoCreateInstance(CLSID_FileOpenDialog, nullptr, CLSCTX_INPROC_SERVER,
                                  IID_PPV_ARGS(&dlg));
    if (SUCCEEDED(hr) && dlg) {
        DWORD opts = 0;
        if (SUCCEEDED(dlg->GetOptions(&opts)))
            dlg->SetOptions(opts | FOS_PICKFOLDERS | FOS_FORCEFILESYSTEM | FOS_PATHMUSTEXIST);
        if (title) dlg->SetTitle(title);
        if (SUCCEEDED(dlg->Show(owner))) {
            IShellItem* item = nullptr;
            if (SUCCEEDED(dlg->GetResult(&item)) && item) {
                PWSTR psz = nullptr;
                if (SUCCEEDED(item->GetDisplayName(SIGDN_FILESYSPATH, &psz)) && psz) {
                    out_path = psz;
                    CoTaskMemFree(psz);
                }
                item->Release();
            }
        }
        dlg->Release();
    }
    if (should_uninit) CoUninitialize();
    return !out_path.empty();
}

bool copy_save_folder_files_w(const std::wstring& src_dir, const std::wstring& dst_dir)
{
    ensure_dir_recursive_w(dst_dir);
    std::wstring pattern = join_path_w(src_dir, L"*");
    WIN32_FIND_DATAW fd = {};
    HANDLE h = FindFirstFileW(pattern.c_str(), &fd);
    if (h == INVALID_HANDLE_VALUE) return false;
    bool ok = true;
    int copied = 0;
    do {
        if (fd.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) continue;
        std::wstring src_file = join_path_w(src_dir, fd.cFileName);
        std::wstring dst_file = join_path_w(dst_dir, fd.cFileName);
        if (CopyFileW(src_file.c_str(), dst_file.c_str(), FALSE)) {
            copied++;
        } else {
            ok = false;
        }
    } while (FindNextFileW(h, &fd));
    FindClose(h);
    return ok && copied > 0;
}

// ---------------------------------------------------------------------------
// Recursive PS3 save folder detection & import
// ---------------------------------------------------------------------------
void collect_save_candidates_w(const std::wstring& dir, int depth, std::vector<std::wstring>& out)
{
    if (!dir_exists_w(dir)) return;
    if (file_exists_w(join_path_w(dir, L"PARAM.SFO"))) {
        out.push_back(dir);
        return;
    }
    if (depth >= 3) return;
    std::wstring pattern = join_path_w(dir, L"*");
    WIN32_FIND_DATAW fd = {};
    HANDLE h = FindFirstFileW(pattern.c_str(), &fd);
    if (h == INVALID_HANDLE_VALUE) return;
    do {
        if (!(fd.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY)) continue;
        if (wcscmp(fd.cFileName, L".") == 0 || wcscmp(fd.cFileName, L"..") == 0) continue;
        collect_save_candidates_w(join_path_w(dir, fd.cFileName), depth + 1, out);
    } while (FindNextFileW(h, &fd));
    FindClose(h);
}

void set_inline_banner(PickerState* st, const std::wstring& text, bool is_warning)
{
    st->banner_text = text;
    st->banner_is_warning = is_warning;
    if (st->hwnd) InvalidateRect(st->hwnd, nullptr, FALSE);
}

bool import_from_paths_w(PickerState* st, const std::vector<std::wstring>& roots)
{
    std::vector<std::wstring> candidates;
    for (const std::wstring& r : roots) {
        if (dir_exists_w(r)) {
            collect_save_candidates_w(r, 0, candidates);
        }
    }

    if (candidates.empty()) {
        set_inline_banner(st, L"No PS3 save (PARAM.SFO) was found in that folder.", true);
        return false;
    }

    std::wstring root_w = utf8_to_wide(st->save_root ? st->save_root : "");
    ensure_dir_recursive_w(root_w);

    const char* want_prefix = (st->prefix && st->prefix[0]) ? st->prefix : "";
    const size_t want_len = strlen(want_prefix);

    int imported_count = 0;
    int skipped_prefix = 0;
    std::string last_imported_dir;
    std::wstring last_imported_label;
    std::wstring last_mismatch_dir;

    for (const std::wstring& src_dir : candidates) {
        char canonical[CELL_SAVEDATA_DIRNAME_SIZE] = {};
        char sub[CELL_SAVEDATA_SYSP_SUBTITLE_SIZE] = {};
        char title[CELL_SAVEDATA_SYSP_TITLE_SIZE] = {};
        char detail[CELL_SAVEDATA_SYSP_DETAIL_SIZE] = {};
        char lp[CELL_SAVEDATA_SYSP_LPARAM_SIZE] = {};
        uint32_t attr = 0;

        std::vector<uint8_t> sfo_bytes;
        if (read_file_bytes_w(join_path_w(src_dir, L"PARAM.SFO"), sfo_bytes, 65536u)) {
            ps3_psf_get_string(sfo_bytes.data(), sfo_bytes.size(), "SAVEDATA_DIRECTORY",
                               canonical, sizeof(canonical));
            ps3_psf_parse(sfo_bytes.data(), sfo_bytes.size(),
                          title, sizeof(title), sub, sizeof(sub),
                          detail, sizeof(detail), &attr, lp, sizeof(lp));
        }
        if (!is_safe_dirname_str(canonical)) {
            std::string fallback = wide_to_utf8(base_name_w(src_dir));
            strncpy_s(canonical, sizeof(canonical), fallback.c_str(), _TRUNCATE);
        }
        if (!is_safe_dirname_str(canonical)) continue;

        std::wstring dir_w = utf8_to_wide(canonical);
        if (want_len > 0 && strncmp(canonical, want_prefix, want_len) != 0) {
            skipped_prefix++;
            last_mismatch_dir = dir_w;
            continue;
        }

        std::wstring dst_dir = join_path_w(root_w, dir_w);
        if (dir_exists_w(dst_dir)) {
            std::wstring label = sub[0] ? utf8_to_wide(sub) : dir_w;
            std::wstring msg = L"A save named \"" + label + L"\" (" + dir_w +
                               L") already exists.\n\nOverwrite it?";
            int ans = MessageBoxW(st->hwnd, msg.c_str(), L"Overwrite Existing Save",
                                  MB_YESNO | MB_ICONQUESTION | MB_TOPMOST);
            if (ans != IDYES) continue;
        }

        if (copy_save_folder_files_w(src_dir, dst_dir)) {
            imported_count++;
            last_imported_dir = canonical;
            last_imported_label = sub[0] ? utf8_to_wide(sub) : dir_w;
        }
    }

    if (imported_count > 0) {
        const wchar_t* cat = friendly_category(st->prefix);
        g_pending_banner.active = true;
        g_pending_banner.is_warning = false;
        g_pending_banner.select_dir = last_imported_dir;
        if (imported_count == 1) {
            g_pending_banner.message = L"Imported \"" + last_imported_label +
                                       L"\" \u2014 click Load " + cat + L" to apply it.";
        } else {
            wchar_t msg[192];
            swprintf_s(msg, L"Imported %d saves \u2014 select one and click Load %s.",
                       imported_count, cat);
            g_pending_banner.message = msg;
        }
        return true;
    }

    if (skipped_prefix > 0 && want_len > 0) {
        const wchar_t* cat = friendly_category(st->prefix);
        std::wstring msg = std::wstring(L"Not a ") + cat + L" save (expected " +
                           utf8_to_wide(want_prefix) + L"*";
        if (!last_mismatch_dir.empty()) {
            msg += L", found " + last_mismatch_dir;
        }
        msg += L").";
        set_inline_banner(st, msg, true);
    }
    return false;
}

bool handle_import_ps3_save(PickerState* st)
{
    std::wstring picked;
    if (!pick_folder_dialog_w(st->hwnd, L"Select a PS3 Save Folder (or extracted zip / PS3\\SAVEDATA)", picked))
        return false;
    return import_from_paths_w(st, { picked });
}

// ---------------------------------------------------------------------------
// Layout & Scroll helpers
// ---------------------------------------------------------------------------
int row_height_for(const PickerState* st, int row)
{
    if (st->has_new_row && row == 0) return (int)kNewCardH;
    return (int)kSaveCardH;
}

float row_y_offset(const PickerState* st, int row)
{
    float y = 0.0f;
    for (int i = 0; i < row; ++i) {
        y += (float)row_height_for(st, i) + kCardGap;
    }
    return y;
}

float total_content_height(const PickerState* st)
{
    if (st->total_rows <= 0) return 0.0f;
    float h = 0.0f;
    for (int i = 0; i < st->total_rows; ++i) {
        h += (float)row_height_for(st, i);
        if (i + 1 < st->total_rows) h += kCardGap;
    }
    return h;
}

RectF compute_list_viewport(const PickerState* st)
{
    float top = kHeaderH + 4.0f;
    if (!st->banner_text.empty()) {
        top += kBannerH + kBannerGap;
    }
    float bottom = kLogicalH - kFooterH - kDetailsH - 16.0f;
    return RectF(kPadX, top, kLogicalW - kPadX * 2.0f, max(60.0f, bottom - top));
}

void clamp_scroll(PickerState* st)
{
    st->list_viewport = compute_list_viewport(st);
    float content_h = total_content_height(st);
    st->max_scroll = max(0.0f, content_h - st->list_viewport.Height);
    if (st->scroll_y < 0.0f) st->scroll_y = 0.0f;
    if (st->scroll_y > st->max_scroll) st->scroll_y = st->max_scroll;
}

void ensure_selected_visible(PickerState* st)
{
    if (st->sel_row < 0 || st->sel_row >= st->total_rows) return;
    clamp_scroll(st);
    float ry = row_y_offset(st, st->sel_row);
    float rh = (float)row_height_for(st, st->sel_row);
    if (ry < st->scroll_y) {
        st->scroll_y = ry;
    } else if (ry + rh > st->scroll_y + st->list_viewport.Height) {
        st->scroll_y = (ry + rh) - st->list_viewport.Height;
    }
    clamp_scroll(st);
}

void set_selection(PickerState* st, int new_row)
{
    if (st->total_rows <= 0) {
        st->sel_row = -1;
        return;
    }
    new_row = max(0, min(st->total_rows - 1, new_row));
    if (new_row != st->sel_row) {
        st->sel_row = new_row;
        ensure_selected_visible(st);
        if (st->hwnd) InvalidateRect(st->hwnd, nullptr, FALSE);
    }
}

bool can_accept_selection(const PickerState* st)
{
    return st->total_rows > 0 && st->sel_row >= 0 && st->sel_row < st->total_rows;
}

void accept_selection(PickerState* st)
{
    if (!can_accept_selection(st)) return;

    if (st->has_new_row && st->sel_row == 0) {
        if (st->new_dir_name && st->new_dir_name[0]) {
            strncpy_s(st->out_selected_dir, CELL_SAVEDATA_DIRNAME_SIZE,
                      st->new_dir_name, _TRUNCATE);
            st->result = 1;
            st->done = true;
            DestroyWindow(st->hwnd);
        }
        return;
    }

    int idx = st->has_new_row ? (st->sel_row - 1) : st->sel_row;
    if (idx < 0 || (u32)idx >= st->item_count) return;
    const CellSaveDataPickerItem& it = st->items[idx];

    if (st->mode == 1) {
        std::wstring label = it.subTitle[0] ? utf8_to_wide(it.subTitle) : utf8_to_wide(it.dirName);
        std::wstring msg = L"Overwrite save \"" + label + L"\"?\n\nYour previous data in this slot will be replaced.";
        if (MessageBoxW(st->hwnd, msg.c_str(), L"Confirm Overwrite",
                        MB_YESNO | MB_ICONQUESTION | MB_TOPMOST) != IDYES)
            return;
    } else if (st->mode == 2) {
        std::wstring label = it.subTitle[0] ? utf8_to_wide(it.subTitle) : utf8_to_wide(it.dirName);
        std::wstring msg = L"Permanently delete \"" + label + L"\" (" +
                           utf8_to_wide(it.dirName) + L")?\n\nThis cannot be undone.";
        if (MessageBoxW(st->hwnd, msg.c_str(), L"Confirm Delete",
                        MB_YESNO | MB_ICONWARNING | MB_TOPMOST) != IDYES)
            return;
    }

    strncpy_s(st->out_selected_dir, CELL_SAVEDATA_DIRNAME_SIZE, it.dirName, _TRUNCATE);
    st->result = 1;
    st->done = true;
    DestroyWindow(st->hwnd);
}

// ---------------------------------------------------------------------------
// GDI+ Drawing helpers
// ---------------------------------------------------------------------------
void add_round_rect(GraphicsPath& path, const RectF& r, float radius)
{
    float d = min(radius * 2.0f, min(r.Width, r.Height));
    if (d <= 0.5f) {
        path.AddRectangle(r);
        return;
    }
    path.AddArc(r.X, r.Y, d, d, 180.0f, 90.0f);
    path.AddArc(r.X + r.Width - d, r.Y, d, d, 270.0f, 90.0f);
    path.AddArc(r.X + r.Width - d, r.Y + r.Height - d, d, d, 0.0f, 90.0f);
    path.AddArc(r.X, r.Y + r.Height - d, d, d, 90.0f, 90.0f);
    path.CloseFigure();
}

void fill_round_rect(Graphics& g, const RectF& r, float radius, const Color& fill)
{
    GraphicsPath p;
    add_round_rect(p, r, radius);
    SolidBrush b(fill);
    g.FillPath(&b, &p);
}

void stroke_round_rect(Graphics& g, const RectF& r, float radius, const Color& stroke, float width = 1.0f,
                       DashStyle dash = DashStyleSolid)
{
    GraphicsPath p;
    add_round_rect(p, r, radius);
    Pen pen(stroke, width);
    pen.SetDashStyle(dash);
    g.DrawPath(&pen, &p);
}

void add_hit(PickerState* st, const RectF& logical_r, int id)
{
    float s = st->scale;
    st->hits.push_back({ RectF(logical_r.X * s, logical_r.Y * s, logical_r.Width * s, logical_r.Height * s), id });
}

int hit_test(const PickerState* st, int px, int py)
{
    for (int i = (int)st->hits.size() - 1; i >= 0; --i) {
        const RectF& r = st->hits[i].r;
        if (px >= r.X && px <= r.X + r.Width && py >= r.Y && py <= r.Y + r.Height)
            return st->hits[i].id;
    }
    return HIT_NONE;
}

void draw_button(Graphics& g, PickerState* st, const RectF& r, const wchar_t* label, int id,
                 const Font& font, const Color& bg, const Color& bg_hover,
                 const Color& border, const Color& fg, bool enabled = true)
{
    bool hover = enabled && (st->hover_id == id);
    fill_round_rect(g, r, 7.0f, enabled ? (hover ? bg_hover : bg) : cBtnDisabled);
    stroke_round_rect(g, r, 7.0f, enabled ? (hover ? cBorderHover : border) : cBorder, 1.0f);

    StringFormat sf;
    sf.SetAlignment(StringAlignmentCenter);
    sf.SetLineAlignment(StringAlignmentCenter);
    sf.SetTrimming(StringTrimmingEllipsisCharacter);
    sf.SetFormatFlags(StringFormatFlagsNoWrap);
    SolidBrush tb(enabled ? fg : cMutedDim);
    g.DrawString(label, -1, &font, r, &sf, &tb);

    if (enabled) add_hit(st, r, id);
}

void draw_accent_button(Graphics& g, PickerState* st, const RectF& r, const wchar_t* label, int id,
                        const Font& font, const Color& bg, const Color& bg_hover, bool enabled = true)
{
    bool hover = enabled && (st->hover_id == id);
    fill_round_rect(g, r, 7.0f, enabled ? (hover ? bg_hover : bg) : cBtnDisabled);
    if (!enabled) stroke_round_rect(g, r, 7.0f, cBorder, 1.0f);

    StringFormat sf;
    sf.SetAlignment(StringAlignmentCenter);
    sf.SetLineAlignment(StringAlignmentCenter);
    sf.SetFormatFlags(StringFormatFlagsNoWrap);
    SolidBrush tb(enabled ? cText : cMutedDim);
    g.DrawString(label, -1, &font, r, &sf, &tb);

    if (enabled) add_hit(st, r, id);
}

void draw_pill(Graphics& g, const RectF& r, const wchar_t* text, const Font& font,
               const Color& bg, const Color& border, const Color& fg)
{
    fill_round_rect(g, r, r.Height * 0.5f, bg);
    stroke_round_rect(g, r, r.Height * 0.5f, border, 1.0f);
    StringFormat sf;
    sf.SetAlignment(StringAlignmentCenter);
    sf.SetLineAlignment(StringAlignmentCenter);
    sf.SetFormatFlags(StringFormatFlagsNoWrap);
    SolidBrush tb(fg);
    g.DrawString(text, -1, &font, r, &sf, &tb);
}

void draw_thumbnail(Graphics& g, const RectF& r, Bitmap* bmp, const wchar_t* badge_text, const Font& font_badge)
{
    GraphicsPath clip_path;
    add_round_rect(clip_path, r, 6.0f);

    GraphicsState saved = g.Save();
    g.SetClip(&clip_path, CombineModeIntersect);

    if (bmp) {
        float iw = (float)bmp->GetWidth();
        float ih = (float)bmp->GetHeight();
        float src_aspect = iw / ih;
        float dst_aspect = r.Width / r.Height;
        RectF src;
        if (src_aspect > dst_aspect) {
            float crop_w = ih * dst_aspect;
            src = RectF((iw - crop_w) * 0.5f, 0.0f, crop_w, ih);
        } else {
            float crop_h = iw / dst_aspect;
            src = RectF(0.0f, (ih - crop_h) * 0.5f, iw, crop_h);
        }
        g.SetInterpolationMode(InterpolationModeHighQualityBicubic);
        g.DrawImage(bmp, r, src.X, src.Y, src.Width, src.Height, UnitPixel);
    } else {
        SolidBrush bg(Color(255, 16, 20, 32));
        g.FillRectangle(&bg, r);
        StringFormat sf;
        sf.SetAlignment(StringAlignmentCenter);
        sf.SetLineAlignment(StringAlignmentCenter);
        SolidBrush tb(cMutedDim);
        g.DrawString(badge_text, -1, &font_badge, r, &sf, &tb);
    }

    g.Restore(saved);
    stroke_round_rect(g, r, 6.0f, Color(90, 255, 255, 255), 1.0f);
}

void paint_picker(PickerState* st, HDC hdc, int client_w, int client_h)
{
    if (client_w <= 0 || client_h <= 0) return;

    HDC mem = CreateCompatibleDC(hdc);
    HBITMAP hbm = CreateCompatibleBitmap(hdc, client_w, client_h);
    HGDIOBJ old_bm = SelectObject(mem, hbm);

    {
        Graphics g(mem);
        g.SetSmoothingMode(SmoothingModeAntiAlias);
        g.SetTextRenderingHint(TextRenderingHintClearTypeGridFit);
        g.SetPixelOffsetMode(PixelOffsetModeHalf);

        g.ScaleTransform(st->scale, st->scale);
        st->hits.clear();

        // Background
        SolidBrush bg_br(cBg);
        g.FillRectangle(&bg_br, 0.0f, 0.0f, kLogicalW, kLogicalH);

        // Fonts (logical DIPs via UnitPixel after ScaleTransform)
        FontFamily fam(L"Segoe UI");
        Font f_title(&fam, 19.0f, FontStyleBold, UnitPixel);
        Font f_sub(&fam, 12.5f, FontStyleRegular, UnitPixel);
        Font f_card_title(&fam, 14.5f, FontStyleBold, UnitPixel);
        Font f_card_meta(&fam, 12.0f, FontStyleRegular, UnitPixel);
        Font f_detail(&fam, 12.0f, FontStyleRegular, UnitPixel);
        Font f_btn(&fam, 12.5f, FontStyleBold, UnitPixel);
        Font f_badge(&fam, 11.0f, FontStyleBold, UnitPixel);
        Font f_plus(&fam, 28.0f, FontStyleRegular, UnitPixel);
        Font f_empty_title(&fam, 16.0f, FontStyleBold, UnitPixel);

        const wchar_t* cat = friendly_category(st->prefix);
        const wchar_t* code = short_category_code(st->prefix);

        // ---------------- Header ----------------
        SolidBrush bar_br(cBar);
        g.FillRectangle(&bar_br, 0.0f, 0.0f, kLogicalW, kHeaderH - 4.0f);
        Pen div_pen(cBorder, 1.0f);
        g.DrawLine(&div_pen, 0.0f, kHeaderH - 4.0f, kLogicalW, kHeaderH - 4.0f);

        std::wstring h_title;
        std::wstring h_sub;
        if (st->mode == 0) {
            h_title = std::wstring(L"Load ") + cat;
            h_sub = L"Choose a save below, or import a PS3 save folder.";
        } else if (st->mode == 1) {
            h_title = std::wstring(L"Save ") + cat;
            h_sub = L"Create a new slot or select an existing save to overwrite.";
        } else {
            h_title = L"Delete Save Data";
            h_sub = L"Select a save to remove it permanently from your saves folder.";
        }

        StringFormat sf_left;
        sf_left.SetAlignment(StringAlignmentNear);
        sf_left.SetLineAlignment(StringAlignmentNear);
        sf_left.SetTrimming(StringTrimmingEllipsisCharacter);
        sf_left.SetFormatFlags(StringFormatFlagsNoWrap);

        SolidBrush text_br(cText);
        SolidBrush muted_br(cMuted);
        g.DrawString(h_title.c_str(), -1, &f_title, RectF(kPadX, 14.0f, 380.0f, 26.0f), &sf_left, &text_br);
        g.DrawString(h_sub.c_str(), -1, &f_sub, RectF(kPadX, 41.0f, 390.0f, 20.0f), &sf_left, &muted_br);

        // Header action buttons (top right)
        float open_w = 104.0f;
        float btn_h = 32.0f;
        float btn_y = 18.0f;
        RectF r_open(kLogicalW - kPadX - open_w, btn_y, open_w, btn_h);
        draw_button(g, st, r_open, L"Open Folder", HIT_OPEN_FOLDER, f_btn, cBtn, cBtnHi, cBorder, cText, true);

        if (st->mode == 0) {
            float imp_w = 148.0f;
            RectF r_imp(r_open.X - 8.0f - imp_w, btn_y, imp_w, btn_h);
            draw_button(g, st, r_imp, L"+ Import PS3 Save", HIT_IMPORT, f_btn,
                        cAccentTint, cAccentTintHi, Color(150, 96, 140, 250), Color(255, 191, 214, 255), true);
        }

        // ---------------- Optional Inline Banner ----------------
        if (!st->banner_text.empty()) {
            RectF br(kPadX, kHeaderH + 4.0f, kLogicalW - kPadX * 2.0f, kBannerH);
            Color bf = st->banner_is_warning ? cWarnTint : cOkTint;
            Color bb = st->banner_is_warning ? cWarnBorder : cOkBorder;
            Color bt = st->banner_is_warning ? Color(255, 253, 224, 130) : Color(255, 134, 239, 172);
            fill_round_rect(g, br, 7.0f, bf);
            stroke_round_rect(g, br, 7.0f, bb, 1.0f);

            StringFormat sf_b;
            sf_b.SetAlignment(StringAlignmentNear);
            sf_b.SetLineAlignment(StringAlignmentCenter);
            sf_b.SetTrimming(StringTrimmingEllipsisCharacter);
            sf_b.SetFormatFlags(StringFormatFlagsNoWrap);
            SolidBrush btb(bt);
            g.DrawString(st->banner_text.c_str(), -1, &f_sub,
                         RectF(br.X + 12.0f, br.Y, br.Width - 24.0f, br.Height), &sf_b, &btb);
        }

        // ---------------- Card List Viewport ----------------
        clamp_scroll(st);
        RectF vp = st->list_viewport;
        bool has_scroll = st->max_scroll > 0.5f;
        float card_w = has_scroll ? (vp.Width - kScrollW - 10.0f) : vp.Width;

        if (st->total_rows == 0) {
            // Empty state card
            RectF er(vp.X, vp.Y + 8.0f, vp.Width, min(vp.Height - 16.0f, 224.0f));
            fill_round_rect(g, er, 12.0f, cDetailBg);
            stroke_round_rect(g, er, 12.0f, cBorderHover, 1.2f, DashStyleDash);

            StringFormat sf_c;
            sf_c.SetAlignment(StringAlignmentCenter);
            sf_c.SetLineAlignment(StringAlignmentCenter);

            std::wstring e_title = std::wstring(L"No ") + cat + L" saves found";
            std::wstring e_desc = (st->mode == 0)
                ? L"Click \"Import PS3 Save\" to pick a downloaded save folder\n(or drag and drop the folder right onto this window)."
                : L"Use \"Open Folder\" to view where your saves are stored.";

            float cy = er.Y + (st->mode == 0 ? 52.0f : 72.0f);
            g.DrawString(e_title.c_str(), -1, &f_empty_title,
                         RectF(er.X + 24.0f, cy, er.Width - 48.0f, 26.0f), &sf_c, &text_br);
            g.DrawString(e_desc.c_str(), -1, &f_sub,
                         RectF(er.X + 36.0f, cy + 32.0f, er.Width - 72.0f, 44.0f), &sf_c, &muted_br);

            if (st->mode == 0) {
                float bw = 186.0f;
                float bh = 36.0f;
                RectF r_eimp(er.X + (er.Width - bw) * 0.5f, cy + 88.0f, bw, bh);
                draw_accent_button(g, st, r_eimp, L"+ Import PS3 Save...", HIT_EMPTY_IMPORT, f_btn, cAccent, cAccentHi, true);
            }
        } else {
            GraphicsState vp_saved = g.Save();
            g.SetClip(vp, CombineModeIntersect);

            float y = vp.Y - st->scroll_y;
            for (int row = 0; row < st->total_rows; ++row) {
                float rh = (float)row_height_for(st, row);
                RectF cr(vp.X, y, card_w, rh);

                if (cr.Y + cr.Height >= vp.Y - 2.0f && cr.Y <= vp.Y + vp.Height + 2.0f) {
                    bool is_sel = (row == st->sel_row);
                    bool is_hov = (st->hover_id == HIT_ROW_BASE + row);
                    Color bg_c = is_sel ? cCardSel : (is_hov ? cCardHover : cCard);
                    Color bd_c = is_sel ? cAccentHi : (is_hov ? cBorderHover : cBorder);
                    fill_round_rect(g, cr, 10.0f, bg_c);
                    stroke_round_rect(g, cr, 10.0f, bd_c, is_sel ? 1.6f : 1.0f);

                    if (is_sel) {
                        fill_round_rect(g, RectF(cr.X + 1.0f, cr.Y + 12.0f, 4.0f, cr.Height - 24.0f), 2.0f, cAccentHi);
                    }

                    if (st->has_new_row && row == 0) {
                        RectF tr(cr.X + 14.0f, cr.Y + (rh - kThumbH) * 0.5f, kThumbW, kThumbH);
                        fill_round_rect(g, tr, 6.0f, cAccentTint);
                        stroke_round_rect(g, tr, 6.0f, Color(140, 96, 140, 250), 1.0f, DashStyleDash);
                        StringFormat sf_p;
                        sf_p.SetAlignment(StringAlignmentCenter);
                        sf_p.SetLineAlignment(StringAlignmentCenter);
                        SolidBrush pb(Color(255, 147, 197, 253));
                        g.DrawString(L"+", -1, &f_plus, tr, &sf_p, &pb);

                        float tx = tr.X + tr.Width + 14.0f;
                        float tw = cr.Width - (tx - cr.X) - 18.0f;
                        std::wstring nt = std::wstring(L"Create New ") + cat + L" Save";
                        g.DrawString(nt.c_str(), -1, &f_card_title, RectF(tx, cr.Y + 16.0f, tw, 22.0f), &sf_left, &text_br);
                        g.DrawString(L"Saves into a new slot without overwriting existing files.", -1, &f_card_meta,
                                     RectF(tx, cr.Y + 39.0f, tw, 20.0f), &sf_left, &muted_br);
                    } else {
                        int idx = st->has_new_row ? (row - 1) : row;
                        const CellSaveDataPickerItem& it = st->items[idx];
                        Bitmap* bmp = (idx >= 0 && (size_t)idx < st->thumbs.size()) ? st->thumbs[idx] : nullptr;

                        RectF tr(cr.X + 14.0f, cr.Y + (rh - kThumbH) * 0.5f, kThumbW, kThumbH);
                        draw_thumbnail(g, tr, bmp, code, f_badge);

                        // Right badge pill
                        float pill_w = it.encrypted ? 74.0f : 56.0f;
                        float pill_h = 22.0f;
                        RectF pr(cr.X + cr.Width - 14.0f - pill_w, cr.Y + 16.0f, pill_w, pill_h);
                        if (it.encrypted) {
                            draw_pill(g, pr, L"PS3 Save", f_badge, cAccentTint, Color(130, 96, 140, 250), Color(255, 191, 214, 255));
                        } else {
                            draw_pill(g, pr, L"Local", f_badge, Color(255, 32, 38, 56), cBorderHover, cMuted);
                        }

                        float tx = tr.X + tr.Width + 14.0f;
                        float tw = pr.X - tx - 10.0f;
                        std::wstring name = it.subTitle[0] ? utf8_to_wide(it.subTitle) : utf8_to_wide(it.dirName);
                        std::wstring meta = format_mtime_friendly(it.mtime);
                        std::wstring snippet = first_line_clean(it.detail);

                        g.DrawString(name.c_str(), -1, &f_card_title, RectF(tx, cr.Y + 13.0f, tw, 22.0f), &sf_left, &text_br);
                        g.DrawString(meta.c_str(), -1, &f_card_meta, RectF(tx, cr.Y + 35.0f, cr.Width - (tx - cr.X) - 16.0f, 17.0f), &sf_left, &muted_br);
                        if (!snippet.empty()) {
                            SolidBrush dim_br(cMutedDim);
                            g.DrawString(snippet.c_str(), -1, &f_card_meta, RectF(tx, cr.Y + 52.0f, cr.Width - (tx - cr.X) - 16.0f, 17.0f), &sf_left, &dim_br);
                        }
                    }

                    // Clamp interactive hit rect to visible viewport intersection
                    RectF vis;
                    RectF::Intersect(vis, cr, vp);
                    if (vis.Height > 0.0f) {
                        add_hit(st, vis, HIT_ROW_BASE + row);
                    }
                }
                y += rh + kCardGap;
            }
            g.Restore(vp_saved);

            // Scrollbar
            if (has_scroll) {
                float track_x = vp.X + vp.Width - kScrollW;
                st->scroll_track = RectF(track_x, vp.Y, kScrollW, vp.Height);
                fill_round_rect(g, st->scroll_track, kScrollW * 0.5f, cScrollTrack);

                float content_h = total_content_height(st);
                float ratio = min(1.0f, vp.Height / content_h);
                float thumb_h = max(32.0f, vp.Height * ratio);
                float frac = (st->max_scroll > 0.0f) ? (st->scroll_y / st->max_scroll) : 0.0f;
                float thumb_y = vp.Y + (vp.Height - thumb_h) * frac;
                st->scroll_thumb = RectF(track_x, thumb_y, kScrollW, thumb_h);

                bool s_hov = st->dragging_scroll || (st->hover_id == HIT_SCROLL_TRACK);
                fill_round_rect(g, st->scroll_thumb, kScrollW * 0.5f, s_hov ? cScrollThumbHi : cScrollThumb);
                add_hit(st, st->scroll_track, HIT_SCROLL_TRACK);
            } else {
                st->scroll_track = RectF(0, 0, 0, 0);
                st->scroll_thumb = RectF(0, 0, 0, 0);
            }
        }

        // ---------------- Selected Details Strip ----------------
        RectF dr(kPadX, kLogicalH - kFooterH - kDetailsH - 8.0f, kLogicalW - kPadX * 2.0f, kDetailsH);
        fill_round_rect(g, dr, 8.0f, cDetailBg);
        stroke_round_rect(g, dr, 8.0f, cBorder, 1.0f);

        StringFormat sf_wrap;
        sf_wrap.SetAlignment(StringAlignmentNear);
        sf_wrap.SetLineAlignment(StringAlignmentNear);
        sf_wrap.SetTrimming(StringTrimmingEllipsisWord);

        StringFormat sf_right;
        sf_right.SetAlignment(StringAlignmentFar);
        sf_right.SetLineAlignment(StringAlignmentNear);
        sf_right.SetFormatFlags(StringFormatFlagsNoWrap);

        SolidBrush dim_br(cMutedDim);

        if (!can_accept_selection(st)) {
            g.DrawString(L"Tip: Downloaded PS3 rosters (for example Operation Sports / OSFM saves) are decrypted automatically on load.",
                         -1, &f_detail, RectF(dr.X + 14.0f, dr.Y + 12.0f, dr.Width - 28.0f, 36.0f), &sf_wrap, &muted_br);
        } else if (st->has_new_row && st->sel_row == 0) {
            std::wstring info = L"A new save folder will be created automatically.";
            g.DrawString(info.c_str(), -1, &f_detail,
                         RectF(dr.X + 14.0f, dr.Y + 10.0f, dr.Width - 28.0f, 22.0f), &sf_wrap, &muted_br);
            if (st->new_dir_name && st->new_dir_name[0]) {
                std::wstring folder = L"Folder: " + utf8_to_wide(st->new_dir_name);
                g.DrawString(folder.c_str(), -1, &f_detail,
                             RectF(dr.X + 14.0f, dr.Y + 33.0f, dr.Width - 28.0f, 18.0f), &sf_left, &dim_br);
            }
        } else {
            int idx = st->has_new_row ? (st->sel_row - 1) : st->sel_row;
            const CellSaveDataPickerItem& it = st->items[idx];
            std::wstring detail = clean_multiline(it.detail);
            if (detail.empty()) detail = L"No description provided for this save.";
            g.DrawString(detail.c_str(), -1, &f_detail,
                         RectF(dr.X + 14.0f, dr.Y + 9.0f, dr.Width - 28.0f, 28.0f), &sf_wrap, &muted_br);

            std::wstring folder = L"Folder: " + utf8_to_wide(it.dirName);
            g.DrawString(folder.c_str(), -1, &f_detail,
                         RectF(dr.X + 14.0f, dr.Y + 37.0f, dr.Width * 0.62f, 18.0f), &sf_left, &dim_br);
            if (it.encrypted) {
                SolidBrush ok_br(Color(255, 134, 239, 172));
                g.DrawString(L"Auto-decrypts on load", -1, &f_detail,
                             RectF(dr.X + dr.Width * 0.62f, dr.Y + 37.0f, dr.Width * 0.38f - 14.0f, 18.0f), &sf_right, &ok_br);
            }
        }

        // ---------------- Footer ----------------
        float fy = kLogicalH - kFooterH;
        g.DrawLine(&div_pen, 0.0f, fy, kLogicalW, fy);
        g.FillRectangle(&bar_br, 0.0f, fy + 1.0f, kLogicalW, kFooterH - 1.0f);

        const wchar_t* hint = (st->mode == 0) ? L"X / A / Enter to load \u2022 O / B / Esc to cancel"
                            : (st->mode == 1) ? L"X / A / Enter to save \u2022 O / B / Esc to cancel"
                                              : L"X / A / Enter to delete \u2022 O / B / Esc to close";
        g.DrawString(hint, -1, &f_sub,
                     RectF(kPadX, fy + 21.0f, 340.0f, 20.0f), &sf_left, &dim_br);

        bool can_ok = can_accept_selection(st);
        std::wstring primary_label;
        if (st->mode == 0) {
            primary_label = std::wstring(L"Load ") + cat;
        } else if (st->mode == 1) {
            primary_label = (st->has_new_row && st->sel_row == 0) ? L"Create New Save" : L"Overwrite Save";
        } else {
            primary_label = L"Delete Save";
        }

        float p_w = 148.0f;
        float c_w = 92.0f;
        float fb_h = 34.0f;
        float fb_y = fy + (kFooterH - fb_h) * 0.5f;

        RectF r_primary(kLogicalW - kPadX - p_w, fb_y, p_w, fb_h);
        RectF r_cancel(r_primary.X - 10.0f - c_w, fb_y, c_w, fb_h);

        draw_button(g, st, r_cancel, (st->mode == 2) ? L"Close" : L"Cancel",
                    HIT_CANCEL, f_btn, cBtn, cBtnHi, cBorder, cText, true);

        Color p_bg = (st->mode == 2) ? cDanger : cAccent;
        Color p_hi = (st->mode == 2) ? cDangerHi : cAccentHi;
        draw_accent_button(g, st, r_primary, primary_label.c_str(), HIT_PRIMARY, f_btn, p_bg, p_hi, can_ok);
    }

    BitBlt(hdc, 0, 0, client_w, client_h, mem, 0, 0, SRCCOPY);
    SelectObject(mem, old_bm);
    DeleteObject(hbm);
    DeleteDC(mem);
}

bool read_merged_pad(u16& out_buttons, int& out_nav_dir)
{
    out_buttons = 0;
    out_nav_dir = 0;
    bool any = false;
    for (u32 p = 0; p < 4; ++p) {
        u16 b = 0;
        u8 lx = 128, ly = 128;
        if (!cellPadHostGetState(p, &b, &lx, &ly))
            continue;
        any = true;
        out_buttons |= b;
        if ((b & CELL_PAD_CTRL_UP) || ly < kStickUpThresh)
            out_nav_dir = -1;
        else if ((b & CELL_PAD_CTRL_DOWN) || ly > kStickDownThresh)
            out_nav_dir = 1;
    }
    return any;
}

bool picker_can_accept_pad(HWND hwnd)
{
    if (!hwnd || !IsWindowEnabled(hwnd))
        return false;
    HWND fg = GetForegroundWindow();
    if (fg) {
        DWORD fg_pid = 0;
        GetWindowThreadProcessId(fg, &fg_pid);
        if (fg_pid != GetCurrentProcessId())
            return false;
    }
    return true;
}

void poll_pad(PickerState* st)
{
    if (!st || st->done)
        return;

    u16 cur_btns = 0;
    int cur_dir = 0;
    read_merged_pad(cur_btns, cur_dir);

    if (!picker_can_accept_pad(st->hwnd)) {
        st->pad_wait_release |= cur_btns;
        st->pad_prev_buttons = cur_btns;
        st->pad_nav_dir = 0;
        if (st->pad_pending_action != PAD_ACT_NONE) {
            st->pad_pending_action = PAD_ACT_NONE;
            if (st->hover_id == HIT_PRIMARY || st->hover_id == HIT_CANCEL) {
                st->hover_id = HIT_NONE;
                InvalidateRect(st->hwnd, nullptr, FALSE);
            }
        }
        return;
    }

    st->pad_wait_release &= cur_btns;
    u16 eff = cur_btns & ~st->pad_wait_release;
    u16 pressed = eff & ~st->pad_prev_buttons;
    u16 released = st->pad_prev_buttons & ~eff;
    st->pad_prev_buttons = eff;

    // Suppress initial up/down movement until any held up/down button is released.
    if (st->pad_wait_release & (CELL_PAD_CTRL_UP | CELL_PAD_CTRL_DOWN))
        cur_dir = 0;

    ULONGLONG now = GetTickCount64();
    if (cur_dir != st->pad_nav_dir) {
        st->pad_nav_dir = cur_dir;
        if (cur_dir != 0) {
            set_selection(st, st->sel_row + cur_dir);
            st->pad_nav_next_ms = now + kPadRepeatDelayMs;
        }
    } else if (cur_dir != 0 && now >= st->pad_nav_next_ms) {
        set_selection(st, st->sel_row + cur_dir);
        st->pad_nav_next_ms = now + kPadRepeatRateMs;
    }

    if (pressed & CELL_PAD_CTRL_L1)
        set_selection(st, max(0, st->sel_row - 4));
    if (pressed & CELL_PAD_CTRL_R1)
        set_selection(st, st->sel_row + 4);

    constexpr u16 kAcceptMask = CELL_PAD_CTRL_CROSS | CELL_PAD_CTRL_START;
    constexpr u16 kCancelMask = CELL_PAD_CTRL_CIRCLE;

    if ((pressed & kAcceptMask) && can_accept_selection(st)) {
        st->pad_pending_action = PAD_ACT_ACCEPT;
        st->hover_id = HIT_PRIMARY;
        InvalidateRect(st->hwnd, nullptr, FALSE);
    } else if (pressed & kCancelMask) {
        st->pad_pending_action = PAD_ACT_CANCEL;
        st->hover_id = HIT_CANCEL;
        InvalidateRect(st->hwnd, nullptr, FALSE);
    }

    if (st->pad_pending_action == PAD_ACT_ACCEPT &&
        (released & kAcceptMask) && !(eff & kAcceptMask)) {
        st->pad_pending_action = PAD_ACT_NONE;
        accept_selection(st);
        return;
    }

    if (st->pad_pending_action == PAD_ACT_CANCEL &&
        (released & kCancelMask) && !(eff & kCancelMask)) {
        st->pad_pending_action = PAD_ACT_NONE;
        st->result = 0;
        st->done = true;
        DestroyWindow(st->hwnd);
        return;
    }
}

// ---------------------------------------------------------------------------
// Window procedure
// ---------------------------------------------------------------------------
LRESULT CALLBACK picker_wnd_proc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp)
{
    PickerState* st = (PickerState*)GetWindowLongPtrW(hwnd, GWLP_USERDATA);

    switch (msg) {
    case WM_CREATE: {
        CREATESTRUCTW* cs = (CREATESTRUCTW*)lp;
        st = (PickerState*)cs->lpCreateParams;
        st->hwnd = hwnd;
        SetWindowLongPtrW(hwnd, GWLP_USERDATA, (LONG_PTR)st);
        apply_dark_titlebar(hwnd);
        if (st->mode == 0) {
            DragAcceptFiles(hwnd, TRUE);
        }
        u16 init_btns = 0;
        int init_dir = 0;
        read_merged_pad(init_btns, init_dir);
        st->pad_wait_release = init_btns;
        st->pad_prev_buttons = 0;
        st->pad_nav_dir = init_dir;
        st->pad_nav_next_ms = GetTickCount64() + kPadRepeatDelayMs;
        if (SetTimer(hwnd, kPadTimerId, kPadPollMs, nullptr)) {
            st->pad_timer_active = true;
        }
        return 0;
    }

    case WM_TIMER:
        if (wp == kPadTimerId && st) {
            poll_pad(st);
            return 0;
        }
        break;

    case WM_ERASEBKGND:
        return 1;

    case WM_PAINT: {
        PAINTSTRUCT ps;
        HDC hdc = BeginPaint(hwnd, &ps);
        if (st) {
            RECT rc;
            GetClientRect(hwnd, &rc);
            paint_picker(st, hdc, rc.right - rc.left, rc.bottom - rc.top);
        }
        EndPaint(hwnd, &ps);
        return 0;
    }

    case WM_SETCURSOR: {
        if (st && LOWORD(lp) == HTCLIENT) {
            POINT pt;
            GetCursorPos(&pt);
            ScreenToClient(hwnd, &pt);
            int hit = hit_test(st, pt.x, pt.y);
            SetCursor(LoadCursorA(nullptr, (hit != HIT_NONE) ? IDC_HAND : IDC_ARROW));
            return TRUE;
        }
        break;
    }

    case WM_MOUSEMOVE: {
        if (!st) break;
        int px = GET_X_LPARAM(lp);
        int py = GET_Y_LPARAM(lp);

        if (st->dragging_scroll) {
            float ly = (float)py / st->scale;
            float movable = max(1.0f, st->scroll_track.Height - st->scroll_thumb.Height);
            float thumb_top = ly - st->drag_offset_y;
            float frac = (thumb_top - st->scroll_track.Y) / movable;
            frac = max(0.0f, min(1.0f, frac));
            st->scroll_y = frac * st->max_scroll;
            clamp_scroll(st);
            InvalidateRect(hwnd, nullptr, FALSE);
            return 0;
        }

        if (!st->tracking_mouse) {
            TRACKMOUSEEVENT tme = {};
            tme.cbSize = sizeof(tme);
            tme.dwFlags = TME_LEAVE;
            tme.hwndTrack = hwnd;
            if (TrackMouseEvent(&tme)) st->tracking_mouse = true;
        }

        int hit = hit_test(st, px, py);
        if (hit != st->hover_id) {
            st->hover_id = hit;
            InvalidateRect(hwnd, nullptr, FALSE);
        }
        return 0;
    }

    case WM_MOUSELEAVE:
        if (st) {
            st->tracking_mouse = false;
            if (st->hover_id != HIT_NONE) {
                st->hover_id = HIT_NONE;
                InvalidateRect(hwnd, nullptr, FALSE);
            }
        }
        return 0;

    case WM_CAPTURECHANGED:
        if (st) st->dragging_scroll = false;
        return 0;

    case WM_LBUTTONUP:
        if (st && st->dragging_scroll) {
            st->dragging_scroll = false;
            ReleaseCapture();
            InvalidateRect(hwnd, nullptr, FALSE);
            return 0;
        }
        break;

    case WM_LBUTTONDOWN: {
        if (!st) break;
        int px = GET_X_LPARAM(lp);
        int py = GET_Y_LPARAM(lp);
        int hit = hit_test(st, px, py);

        if (hit == HIT_SCROLL_TRACK && st->max_scroll > 0.0f) {
            float ly = (float)py / st->scale;
            if (ly >= st->scroll_thumb.Y && ly <= st->scroll_thumb.Y + st->scroll_thumb.Height) {
                st->drag_offset_y = ly - st->scroll_thumb.Y;
            } else {
                st->drag_offset_y = st->scroll_thumb.Height * 0.5f;
                float movable = max(1.0f, st->scroll_track.Height - st->scroll_thumb.Height);
                float frac = (ly - st->drag_offset_y - st->scroll_track.Y) / movable;
                st->scroll_y = max(0.0f, min(1.0f, frac)) * st->max_scroll;
                clamp_scroll(st);
            }
            st->dragging_scroll = true;
            SetCapture(hwnd);
            InvalidateRect(hwnd, nullptr, FALSE);
            return 0;
        }

        if (hit >= HIT_ROW_BASE) {
            set_selection(st, hit - HIT_ROW_BASE);
            return 0;
        }

        if (hit == HIT_PRIMARY) {
            accept_selection(st);
            return 0;
        }
        if (hit == HIT_CANCEL) {
            st->result = 0;
            st->done = true;
            DestroyWindow(hwnd);
            return 0;
        }
        if (hit == HIT_OPEN_FOLDER) {
            std::wstring root_w = utf8_to_wide(st->save_root ? st->save_root : "");
            if (!root_w.empty()) {
                ensure_dir_recursive_w(root_w);
                ShellExecuteW(nullptr, L"open", root_w.c_str(), nullptr, nullptr, SW_SHOWNORMAL);
            }
            return 0;
        }
        if (hit == HIT_IMPORT || hit == HIT_EMPTY_IMPORT) {
            if (handle_import_ps3_save(st)) {
                if (st->out_refresh_requested) *st->out_refresh_requested = 1;
                st->result = 0;
                st->done = true;
                DestroyWindow(hwnd);
            }
            return 0;
        }
        return 0;
    }

    case WM_LBUTTONDBLCLK: {
        if (!st) break;
        int hit = hit_test(st, GET_X_LPARAM(lp), GET_Y_LPARAM(lp));
        if (hit >= HIT_ROW_BASE) {
            set_selection(st, hit - HIT_ROW_BASE);
            accept_selection(st);
            return 0;
        }
        return 0;
    }

    case WM_MOUSEWHEEL: {
        if (!st || st->max_scroll <= 0.0f) return 0;
        int delta = GET_WHEEL_DELTA_WPARAM(wp);
        st->scroll_y -= ((float)delta / (float)WHEEL_DELTA) * 48.0f;
        clamp_scroll(st);
        InvalidateRect(hwnd, nullptr, FALSE);
        return 0;
    }

    case WM_KEYDOWN: {
        if (!st) break;
        switch (wp) {
        case VK_UP:
            set_selection(st, max(0, st->sel_row - 1));
            return 0;
        case VK_DOWN:
            set_selection(st, st->sel_row + 1);
            return 0;
        case VK_HOME:
            set_selection(st, 0);
            return 0;
        case VK_END:
            set_selection(st, st->total_rows - 1);
            return 0;
        case VK_PRIOR:
            set_selection(st, max(0, st->sel_row - 4));
            return 0;
        case VK_NEXT:
            set_selection(st, st->sel_row + 4);
            return 0;
        case VK_RETURN:
            accept_selection(st);
            return 0;
        case VK_ESCAPE:
            st->result = 0;
            st->done = true;
            DestroyWindow(hwnd);
            return 0;
        }
        break;
    }

    case WM_DROPFILES: {
        if (!st || st->mode != 0) {
            DragFinish((HDROP)wp);
            return 0;
        }
        HDROP hDrop = (HDROP)wp;
        UINT count = DragQueryFileW(hDrop, 0xFFFFFFFF, nullptr, 0);
        std::vector<std::wstring> dropped;
        for (UINT i = 0; i < count; ++i) {
            UINT len = DragQueryFileW(hDrop, i, nullptr, 0);
            if (len == 0) continue;
            std::wstring path((size_t)len, L'\0');
            DragQueryFileW(hDrop, i, path.data(), len + 1);
            dropped.push_back(path);
        }
        DragFinish(hDrop);
        if (!dropped.empty() && import_from_paths_w(st, dropped)) {
            if (st->out_refresh_requested) *st->out_refresh_requested = 1;
            st->result = 0;
            st->done = true;
            DestroyWindow(hwnd);
        }
        return 0;
    }

    case WM_DPICHANGED: {
        if (st && lp) {
            st->scale = (float)HIWORD(wp) / 96.0f;
            RECT* suggested = (RECT*)lp;
            SetWindowPos(hwnd, nullptr, suggested->left, suggested->top,
                         suggested->right - suggested->left,
                         suggested->bottom - suggested->top,
                         SWP_NOZORDER | SWP_NOACTIVATE);
            InvalidateRect(hwnd, nullptr, FALSE);
        }
        return 0;
    }

    case WM_CLOSE:
        if (st) {
            st->result = 0;
            st->done = true;
        }
        DestroyWindow(hwnd);
        return 0;

    case WM_DESTROY:
        if (st) {
            if (st->pad_timer_active) {
                KillTimer(hwnd, kPadTimerId);
                st->pad_timer_active = false;
            }
            free_thumbnails(st);
        }
        return 0;
    }

    return DefWindowProcW(hwnd, msg, wp, lp);
}

void register_picker_class()
{
    static bool s_registered = false;
    if (s_registered) return;
    WNDCLASSEXW wc = {};
    wc.cbSize = sizeof(wc);
    wc.style = CS_DBLCLKS;
    wc.lpfnWndProc = picker_wnd_proc;
    wc.hInstance = GetModuleHandleW(nullptr);
    wc.hCursor = LoadCursorA(nullptr, IDC_ARROW);
    wc.hbrBackground = nullptr;
    wc.lpszClassName = kPickerClassName;
    if (RegisterClassExW(&wc) || GetLastError() == ERROR_CLASS_ALREADY_EXISTS)
        s_registered = true;
}

void compute_target_rect(RECT& out_area, POINT& out_anchor)
{
    HWND game_wnd = FindWindowA("ps3recomp_d3d12", nullptr);
    if (game_wnd && GetWindowRect(game_wnd, &out_area) &&
        out_area.right > out_area.left && out_area.bottom > out_area.top) {
        out_anchor = { (out_area.left + out_area.right) / 2, (out_area.top + out_area.bottom) / 2 };
        return;
    }
    MONITORINFO mi = {};
    mi.cbSize = sizeof(mi);
    HMONITOR mon = MonitorFromPoint({ 0, 0 }, MONITOR_DEFAULTTOPRIMARY);
    if (GetMonitorInfoW(mon, &mi)) {
        out_area = mi.rcWork;
    } else {
        out_area = { 0, 0, GetSystemMetrics(SM_CXSCREEN), GetSystemMetrics(SM_CYSCREEN) };
    }
    out_anchor = { (out_area.left + out_area.right) / 2, (out_area.top + out_area.bottom) / 2 };
}

} // namespace

extern "C" int mlb16_savedata_picker_win32(
    int mode,
    const char* save_root,
    const char* prefix,
    const CellSaveDataPickerItem* items,
    u32 item_count,
    const char* new_dir_name,
    const char* new_title,
    char out_selected_dir[CELL_SAVEDATA_DIRNAME_SIZE],
    int* out_refresh_requested)
{
    if (out_selected_dir) out_selected_dir[0] = '\0';
    if (out_refresh_requested) *out_refresh_requested = 0;

    ensure_gdiplus_started();
    register_picker_class();

    PickerState st;
    st.mode = mode;
    st.save_root = save_root;
    st.prefix = prefix;
    st.items = items;
    st.item_count = item_count;
    st.new_dir_name = new_dir_name;
    st.new_title = new_title;
    st.out_selected_dir = out_selected_dir;
    st.out_refresh_requested = out_refresh_requested;
    st.has_new_row = (mode == 1 && new_dir_name && new_dir_name[0]);
    st.total_rows = (int)item_count + (st.has_new_row ? 1 : 0);
    st.sel_row = (st.total_rows > 0) ? 0 : -1;

    // Apply pending import banner (if we just refreshed after an import)
    if (g_pending_banner.active) {
        st.banner_text = g_pending_banner.message;
        st.banner_is_warning = g_pending_banner.is_warning;
        if (!g_pending_banner.select_dir.empty()) {
            for (u32 i = 0; i < item_count; ++i) {
                if (strcmp(items[i].dirName, g_pending_banner.select_dir.c_str()) == 0) {
                    st.sel_row = st.has_new_row ? (int)(i + 1) : (int)i;
                    break;
                }
            }
        }
        g_pending_banner = {};
    }

    load_all_thumbnails(&st);

    RECT area = {};
    POINT anchor = {};
    compute_target_rect(area, anchor);
    st.scale = get_monitor_dpi_scale(anchor);

    MONITORINFO mi = {};
    mi.cbSize = sizeof(mi);
    HMONITOR mon = MonitorFromPoint(anchor, MONITOR_DEFAULTTOPRIMARY);
    RECT work = area;
    if (GetMonitorInfoW(mon, &mi)) work = mi.rcWork;
    float max_w = (float)(work.right - work.left) * 0.90f;
    float max_h = (float)(work.bottom - work.top) * 0.90f;
    if (kLogicalW * st.scale > max_w) st.scale = max_w / kLogicalW;
    if (kLogicalH * st.scale > max_h) st.scale = max_h / kLogicalH;
    if (st.scale < 0.75f) st.scale = 0.75f;

    const wchar_t* title = (mode == 0) ? L"MLB The Show 16 \u2014 Load Save Data"
                         : (mode == 1) ? L"MLB The Show 16 \u2014 Save Data"
                                       : L"MLB The Show 16 \u2014 Delete Save Data";

    const DWORD style = WS_POPUP | WS_CAPTION | WS_SYSMENU;
    const DWORD ex_style = WS_EX_TOPMOST | WS_EX_DLGMODALFRAME;
    RECT wr = { 0, 0, (LONG)lroundf(kLogicalW * st.scale), (LONG)lroundf(kLogicalH * st.scale) };
    AdjustWindowRectEx(&wr, style, FALSE, ex_style);
    int ww = wr.right - wr.left;
    int wh = wr.bottom - wr.top;
    int wx = area.left + ((area.right - area.left) - ww) / 2;
    int wy = area.top + ((area.bottom - area.top) - wh) / 2;

    // Deliberately unowned (hwndParent = NULL) to avoid cross-thread deadlocks
    // with the D3D12 frame_clock window thread.
    HWND hwnd = CreateWindowExW(
        ex_style, kPickerClassName, title, style,
        wx, wy, ww, wh,
        nullptr, nullptr, GetModuleHandleW(nullptr), &st);
    if (!hwnd) {
        free_thumbnails(&st);
        return -1;
    }

    ensure_selected_visible(&st);
    ShowWindow(hwnd, SW_SHOWNORMAL);
    UpdateWindow(hwnd);
    BringWindowToTop(hwnd);
    SetForegroundWindow(hwnd);
    SetCursor(LoadCursorA(nullptr, IDC_ARROW));

    MSG msg;
    while (!st.done && GetMessageW(&msg, nullptr, 0, 0) > 0) {
        TranslateMessage(&msg);
        DispatchMessageW(&msg);
    }

    return st.result;
}

#else

#include "savedata_picker_win32.h"

extern "C" int mlb16_savedata_picker_win32(
    int, const char*, const char*, const CellSaveDataPickerItem*, u32,
    const char*, const char*, char out_selected_dir[CELL_SAVEDATA_DIRNAME_SIZE],
    int* out_refresh_requested)
{
    if (out_selected_dir) out_selected_dir[0] = '\0';
    if (out_refresh_requested) *out_refresh_requested = 0;
    return -1;
}

#endif
