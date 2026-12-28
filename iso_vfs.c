#define _CRT_SECURE_NO_WARNINGS
#include "iso_vfs.h"

#ifdef _WIN32
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <bcrypt.h>
#pragma comment(lib, "bcrypt.lib")

#include <ctype.h>
#include <io.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define SECTOR_SIZE      2048
#define MAX_EXTENTS      16
#define MAX_ISO_ENTRIES  2048
#define MAX_OPEN_FILES   128
#define MAX_OPEN_DIRS    64
#define MAX_UNENC_REG    16
#define BLOCK_SECTORS      64u                          /* 128 KB per cached block */
#define BLOCK_BYTES        (BLOCK_SECTORS * SECTOR_SIZE)
#define BLOCK_CACHE_SLOTS  128u                         /* 16 MB decrypted LRU cache */

typedef struct {
    uint32_t lba;
    uint32_t size;
} IsoExtent;

typedef struct {
    char      path[260];
    char      name[128];
    int       parent_idx;
    int       is_dir;
    uint64_t  total_size;
    int       num_extents;
    IsoExtent extents[MAX_EXTENTS];
} IsoEntry;

typedef struct {
    int in_use;
    int entry_idx;
    FILE* folder_file;
    uint64_t folder_size;
} IsoFileSlot;

typedef struct {
    int in_use;
    int dir_entry_idx;
    int next_scan_idx;
    int dot_phase; /* 0 = ".", 1 = "..", 2 = children */
} IsoDirSlot;

typedef struct {
    uint32_t block_lba;
    uint32_t valid_sectors;
    uint64_t last_used;
} BlockCacheMeta;

static CRITICAL_SECTION   s_lock;
static volatile LONG      s_init_state = 0; /* 0 = uninit, 1 = initing, 2 = done */
static int                s_active = 0;
static HANDLE             s_iso_handle = INVALID_HANDLE_VALUE;
static BCRYPT_ALG_HANDLE  s_aes_alg = NULL;
static BCRYPT_KEY_HANDLE  s_aes_key = NULL;

static uint32_t           s_unenc_count = 0;
static uint32_t           s_unenc_start[MAX_UNENC_REG];
static uint32_t           s_unenc_end[MAX_UNENC_REG];

static IsoEntry*          s_entries = NULL;
static int                s_entry_count = 0;
static IsoFileSlot        s_files[MAX_OPEN_FILES];
static IsoDirSlot         s_dirs[MAX_OPEN_DIRS];
static uint32_t           s_total_sectors = 0;
static BlockCacheMeta     s_cache_meta[BLOCK_CACHE_SLOTS];
static uint8_t*           s_cache_data = NULL;
static uint8_t*           s_raw_buf = NULL;
static uint64_t           s_lru_clock = 0;

static uint32_t rd_be32(const uint8_t* p) {
    return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) |
           ((uint32_t)p[2] << 8)  | (uint32_t)p[3];
}

static uint32_t rd_le32(const uint8_t* p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) |
           ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static int hex_to_bytes(const char* hex, uint8_t* out, size_t nbytes) {
    if (!hex || strlen(hex) < nbytes * 2) return -1;
    for (size_t i = 0; i < nbytes; i++) {
        unsigned int v = 0;
        if (sscanf(hex + i * 2, "%2x", &v) != 1) return -1;
        out[i] = (uint8_t)v;
    }
    return 0;
}

static int is_encrypted_sector(uint32_t lba) {
    for (uint32_t i = 0; i < s_unenc_count; i++) {
        if (lba >= s_unenc_start[i] && lba <= s_unenc_end[i])
            return 0;
    }
    return 1;
}

/* Caller holds s_lock. */
static int block_has_encrypted_sector(uint32_t block_lba, uint32_t nsec) {
    if (!s_aes_key || nsec == 0)
        return 0;
    uint32_t end_lba = block_lba + nsec - 1;
    for (uint32_t i = 0; i < s_unenc_count; i++) {
        if (block_lba >= s_unenc_start[i] && end_lba <= s_unenc_end[i])
            return 0;
    }
    return 1;
}

/* Caller holds s_lock. */
static uint32_t read_raw_bytes(uint64_t off, uint8_t* out, uint32_t want) {
    uint32_t total = 0;
    while (total < want) {
        uint64_t cur = off + total;
        OVERLAPPED ov;
        memset(&ov, 0, sizeof(ov));
        ov.Offset = (DWORD)(cur & 0xFFFFFFFFULL);
        ov.OffsetHigh = (DWORD)(cur >> 32);
        DWORD got = 0;
        if (!ReadFile(s_iso_handle, out + total, want - total, &got, &ov) || got == 0)
            break;
        total += got;
    }
    return total;
}

/* Caller holds s_lock. */
static int read_raw_sector(uint32_t lba, uint8_t* out) {
    return read_raw_bytes((uint64_t)lba * SECTOR_SIZE, out, SECTOR_SIZE) == SECTOR_SIZE ? 0 : -1;
}

/* Caller holds s_lock. */
static int get_decrypted_block(uint32_t block_lba) {
    for (uint32_t i = 0; i < BLOCK_CACHE_SLOTS; i++) {
        if (s_cache_meta[i].valid_sectors > 0 && s_cache_meta[i].block_lba == block_lba) {
            s_cache_meta[i].last_used = ++s_lru_clock;
            return (int)i;
        }
    }

    if (block_lba >= s_total_sectors)
        return -1;
    uint32_t want_sectors = BLOCK_SECTORS;
    if (s_total_sectors - block_lba < want_sectors)
        want_sectors = s_total_sectors - block_lba;

    int victim = -1;
    uint64_t oldest = UINT64_MAX;
    for (uint32_t i = 0; i < BLOCK_CACHE_SLOTS; i++) {
        if (s_cache_meta[i].valid_sectors == 0) {
            victim = (int)i;
            break;
        }
        if (s_cache_meta[i].last_used < oldest) {
            oldest = s_cache_meta[i].last_used;
            victim = (int)i;
        }
    }
    if (victim < 0) victim = 0;

    uint8_t* dst_block = s_cache_data + (size_t)victim * BLOCK_BYTES;
    int needs_dec = block_has_encrypted_sector(block_lba, want_sectors);
    uint8_t* read_dst = needs_dec ? s_raw_buf : dst_block;

    uint32_t got_bytes = read_raw_bytes((uint64_t)block_lba * SECTOR_SIZE,
                                        read_dst, want_sectors * SECTOR_SIZE);
    uint32_t got_sectors = got_bytes / SECTOR_SIZE;
    if (got_sectors == 0) {
        s_cache_meta[victim].valid_sectors = 0;
        return -1;
    }

    if (needs_dec) {
        for (uint32_t s = 0; s < got_sectors; s++) {
            uint32_t lba = block_lba + s;
            uint8_t* src = s_raw_buf + (size_t)s * SECTOR_SIZE;
            uint8_t* dst = dst_block + (size_t)s * SECTOR_SIZE;
            if (is_encrypted_sector(lba)) {
                uint8_t iv[16];
                memset(iv, 0, 12);
                iv[12] = (uint8_t)((lba >> 24) & 0xFF);
                iv[13] = (uint8_t)((lba >> 16) & 0xFF);
                iv[14] = (uint8_t)((lba >>  8) & 0xFF);
                iv[15] = (uint8_t)(lba & 0xFF);
                ULONG out_len = 0;
                NTSTATUS st = BCryptDecrypt(s_aes_key, src, SECTOR_SIZE, NULL, iv, 16,
                                            dst, SECTOR_SIZE, &out_len, 0);
                if (st != 0 || out_len != SECTOR_SIZE) {
                    s_cache_meta[victim].valid_sectors = 0;
                    return -1;
                }
            } else {
                memcpy(dst, src, SECTOR_SIZE);
            }
        }
    }

    s_cache_meta[victim].block_lba = block_lba;
    s_cache_meta[victim].valid_sectors = got_sectors;
    s_cache_meta[victim].last_used = ++s_lru_clock;
    return victim;
}

/* Caller holds s_lock. */
static const uint8_t* get_decrypted_sector(uint32_t lba) {
    uint32_t block_lba = lba & ~(BLOCK_SECTORS - 1u);
    uint32_t sec_in_block = lba - block_lba;
    int slot = get_decrypted_block(block_lba);
    if (slot < 0 || sec_in_block >= s_cache_meta[slot].valid_sectors)
        return NULL;
    return s_cache_data + (size_t)slot * BLOCK_BYTES + (size_t)sec_in_block * SECTOR_SIZE;
}

static int find_entry_by_path(const char* norm_path) {
    for (int i = 0; i < s_entry_count; i++) {
        if (_stricmp(s_entries[i].path, norm_path) == 0)
            return i;
    }
    return -1;
}

static void decode_iso_name(const uint8_t* raw, uint8_t nlen, int is_joliet, char* out, size_t cap) {
    if (!is_joliet) {
        size_t copy_len = nlen < cap - 1 ? nlen : cap - 1;
        memcpy(out, raw, copy_len);
        out[copy_len] = '\0';
    } else {
        size_t j = 0;
        for (uint8_t k = 0; k + 1 < nlen && j < cap - 1; k += 2) {
            uint16_t ch = ((uint16_t)raw[k] << 8) | raw[k + 1];
            if (ch == 0) break;
            if (ch < 0x80) {
                out[j++] = (char)ch;
            } else if (ch < 0x800 && j + 2 < cap) {
                out[j++] = (char)(0xC0 | (ch >> 6));
                out[j++] = (char)(0x80 | (ch & 0x3F));
            } else if (j + 3 < cap) {
                out[j++] = (char)(0xE0 | (ch >> 12));
                out[j++] = (char)(0x80 | ((ch >> 6) & 0x3F));
                out[j++] = (char)(0x80 | (ch & 0x3F));
            }
        }
        out[j] = '\0';
    }
    char* semi = strchr(out, ';');
    if (semi) *semi = '\0';
}

static void parse_iso_dir(uint32_t dir_lba, uint32_t dir_len, const char* prefix, int parent_idx, int is_joliet) {
    if (dir_len == 0 || dir_len > 4u * 1024u * 1024u) return;
    uint8_t* buf = (uint8_t*)malloc(dir_len);
    if (!buf) return;

    uint32_t nsec = (dir_len + SECTOR_SIZE - 1) / SECTOR_SIZE;
    for (uint32_t s = 0; s < nsec; s++) {
        const uint8_t* sec = get_decrypted_sector(dir_lba + s);
        if (!sec) { free(buf); return; }
        uint32_t take = (s + 1 == nsec) ? (dir_len - s * SECTOR_SIZE) : SECTOR_SIZE;
        if (take > SECTOR_SIZE) take = SECTOR_SIZE;
        memcpy(buf + s * SECTOR_SIZE, sec, take);
    }

    uint32_t pos = 0;
    while (pos < dir_len) {
        uint8_t rlen = buf[pos];
        if (rlen == 0) {
            pos = ((pos / SECTOR_SIZE) + 1) * SECTOR_SIZE;
            continue;
        }
        if (pos + rlen > dir_len || rlen < 34) break;
        const uint8_t* rec = buf + pos;
        uint32_t elba  = rd_le32(rec + 2);
        uint32_t elen  = rd_le32(rec + 10);
        uint8_t  flags = rec[25];
        uint8_t  nlen  = rec[32];
        if (33 + nlen > rlen) { pos += rlen; continue; }

        /* Skip '.' and '..' */
        if (nlen == 1 && (rec[33] == 0 || rec[33] == 1)) {
            pos += rlen;
            continue;
        }

        char name[128];
        decode_iso_name(rec + 33, nlen, is_joliet, name, sizeof(name));
        if (!name[0]) { pos += rlen; continue; }

        char full[260];
        if (prefix && prefix[0])
            snprintf(full, sizeof(full), "%s/%s", prefix, name);
        else
            snprintf(full, sizeof(full), "%s", name);

        int is_dir = (flags & 2) ? 1 : 0;
        int existing = find_entry_by_path(full);
        if (existing >= 0 && !is_dir && !s_entries[existing].is_dir) {
            /* Multi-extent file continuation */
            IsoEntry* e = &s_entries[existing];
            if (e->num_extents < MAX_EXTENTS) {
                e->extents[e->num_extents].lba = elba;
                e->extents[e->num_extents].size = elen;
                e->num_extents++;
                e->total_size += elen;
            }
        } else if (existing < 0 && s_entry_count < MAX_ISO_ENTRIES) {
            int idx = s_entry_count++;
            IsoEntry* e = &s_entries[idx];
            memset(e, 0, sizeof(*e));
            snprintf(e->path, sizeof(e->path), "%s", full);
            snprintf(e->name, sizeof(e->name), "%s", name);
            e->parent_idx = parent_idx;
            e->is_dir = is_dir;
            e->total_size = elen;
            e->num_extents = 1;
            e->extents[0].lba = elba;
            e->extents[0].size = elen;
            if (is_dir) {
                parse_iso_dir(elba, elen, full, idx, is_joliet);
            }
        }
        pos += rlen;
    }
    free(buf);
}

static void ensure_init(void) {
    if (s_init_state == 2) return;
    ps3_iso_init(NULL, NULL);
}

int ps3_iso_init(const char* iso_path, const char* dkey_hex) {
    if (InterlockedCompareExchange(&s_init_state, 1, 0) != 0) {
        while (s_init_state != 2) Sleep(1);
        return s_active ? 0 : -1;
    }

    InitializeCriticalSection(&s_lock);

    if (!iso_path || !*iso_path) {
        iso_path = getenv("PS3_ISO_PATH");
        if (!iso_path || !*iso_path) {
            s_init_state = 2;
            return -1;
        }
    }
    if (!dkey_hex || !*dkey_hex) {
        dkey_hex = getenv("PS3_ISO_DKEY");
    }

    s_iso_handle = CreateFileA(iso_path, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE,
                               NULL, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
    if (s_iso_handle == INVALID_HANDLE_VALUE) {
        fprintf(stderr, "[iso_vfs] ISO not found at '%s' (disabled)\n", iso_path);
        s_active = 0;
        s_init_state = 2;
        return -1;
    }

    LARGE_INTEGER fsz;
    if (GetFileSizeEx(s_iso_handle, &fsz) && fsz.QuadPart > 0)
        s_total_sectors = (uint32_t)((uint64_t)fsz.QuadPart / SECTOR_SIZE);
    else
        s_total_sectors = 0;

    uint8_t dkey[16];
    if (hex_to_bytes(dkey_hex, dkey, 16) == 0) {
        if (BCryptOpenAlgorithmProvider(&s_aes_alg, BCRYPT_AES_ALGORITHM, NULL, 0) == 0) {
            BCryptSetProperty(s_aes_alg, BCRYPT_CHAINING_MODE,
                              (PUCHAR)BCRYPT_CHAIN_MODE_CBC, sizeof(BCRYPT_CHAIN_MODE_CBC), 0);
            BCryptGenerateSymmetricKey(s_aes_alg, &s_aes_key, NULL, 0, dkey, 16, 0);
        }
    }

    s_cache_data = (uint8_t*)malloc((size_t)BLOCK_CACHE_SLOTS * BLOCK_BYTES);
    s_raw_buf = (uint8_t*)malloc(BLOCK_BYTES);
    s_entries = (IsoEntry*)calloc(MAX_ISO_ENTRIES, sizeof(IsoEntry));
    memset(s_cache_meta, 0, sizeof(s_cache_meta));
    s_lru_clock = 0;
    if (!s_cache_data || !s_raw_buf || !s_entries) {
        free(s_cache_data); s_cache_data = NULL;
        free(s_raw_buf); s_raw_buf = NULL;
        free(s_entries); s_entries = NULL;
        if (s_aes_key) { BCryptDestroyKey(s_aes_key); s_aes_key = NULL; }
        if (s_aes_alg) { BCryptCloseAlgorithmProvider(s_aes_alg, 0); s_aes_alg = NULL; }
        CloseHandle(s_iso_handle);
        s_iso_handle = INVALID_HANDLE_VALUE;
        s_active = 0;
        s_init_state = 2;
        return -1;
    }

    uint8_t s0[SECTOR_SIZE], pvd[SECTOR_SIZE], jvd[SECTOR_SIZE], vd[SECTOR_SIZE];
    int has_pvd = 0, has_jvd = 0;
    if (read_raw_sector(0, s0) == 0) {
        for (uint32_t sec = 16; sec < 32; sec++) {
            if (read_raw_sector(sec, vd) != 0) break;
            if (memcmp(vd + 1, "CD001", 5) != 0) break;
            if (vd[0] == 1 && !has_pvd) {
                memcpy(pvd, vd, SECTOR_SIZE);
                has_pvd = 1;
            } else if (vd[0] == 2 && !has_jvd && vd[88] == 0x25 && vd[89] == 0x2F &&
                       (vd[90] == 0x40 || vd[90] == 0x43 || vd[90] == 0x45)) {
                memcpy(jvd, vd, SECTOR_SIZE);
                has_jvd = 1;
            } else if (vd[0] == 255) {
                break;
            }
        }
    }

    if (has_pvd || has_jvd) {
        uint32_t nreg = rd_be32(s0);
        if (nreg && !s_aes_key) {
            fprintf(stderr, "[iso_vfs] Encrypted ISO requires its disc key via .dkey or PS3_ISO_DKEY.\n");
            free(s_cache_data); s_cache_data = NULL;
            free(s_raw_buf); s_raw_buf = NULL;
            free(s_entries); s_entries = NULL;
            if (s_aes_alg) { BCryptCloseAlgorithmProvider(s_aes_alg, 0); s_aes_alg = NULL; }
            CloseHandle(s_iso_handle);
            s_iso_handle = INVALID_HANDLE_VALUE;
            s_init_state = 2;
            return -1;
        }
        if (nreg == 0) {
            /* Plain/decrypted PS3 ISO: sector 0 has no Redump/3k3y unencrypted-region
             * table, so skip AES sector decryption and read sectors as-is. */
            if (s_aes_key) {
                BCryptDestroyKey(s_aes_key);
                s_aes_key = NULL;
            }
            if (s_aes_alg) {
                BCryptCloseAlgorithmProvider(s_aes_alg, 0);
                s_aes_alg = NULL;
            }
        }
        if (nreg > MAX_UNENC_REG) nreg = MAX_UNENC_REG;
        s_unenc_count = nreg;
        for (uint32_t i = 0; i < nreg; i++) {
            s_unenc_start[i] = rd_be32(s0 + 8 + i * 8);
            s_unenc_end[i]   = rd_be32(s0 + 12 + i * 8);
        }

        const uint8_t* active_vd = has_jvd ? jvd : pvd;
        int is_joliet = has_jvd ? 1 : 0;

        /* Add root entry (idx 0) */
        const uint8_t* root_rec = active_vd + 156;
        uint32_t root_lba = rd_le32(root_rec + 2);
        uint32_t root_len = rd_le32(root_rec + 10);

        IsoEntry* root = &s_entries[s_entry_count++];
        memset(root, 0, sizeof(*root));
        root->path[0] = '\0';
        root->name[0] = '\0';
        root->parent_idx = -1;
        root->is_dir = 1;
        root->total_size = root_len;
        root->num_extents = 1;
        root->extents[0].lba = root_lba;
        root->extents[0].size = root_len;

        parse_iso_dir(root_lba, root_len, "", 0, is_joliet);
        s_active = 1;
        fprintf(stderr, "[iso_vfs] Mounted '%s' (%s, %d entries, %u unencrypted regions)\n",
                iso_path, is_joliet ? "Joliet" : "ISO9660", s_entry_count, s_unenc_count);
    } else {
        fprintf(stderr, "[iso_vfs] Failed to parse PVD in '%s'\n", iso_path);
        free(s_cache_data); s_cache_data = NULL;
        free(s_raw_buf); s_raw_buf = NULL;
        free(s_entries); s_entries = NULL;
        if (s_aes_key) { BCryptDestroyKey(s_aes_key); s_aes_key = NULL; }
        if (s_aes_alg) { BCryptCloseAlgorithmProvider(s_aes_alg, 0); s_aes_alg = NULL; }
        CloseHandle(s_iso_handle);
        s_iso_handle = INVALID_HANDLE_VALUE;
        s_active = 0;
    }

    s_init_state = 2;
    return s_active ? 0 : -1;
}

int ps3_iso_is_active(void) {
    ensure_init();
    return s_active;
}

static int resolve_guest_path(const char* guest_path) {
    if (!guest_path || !s_active) return -1;

    char norm[300];
    size_t i = 0, j = 0;
    while (guest_path[i] && j < sizeof(norm) - 1) {
        char c = guest_path[i++];
        if (c == '\\') c = '/';
        if (c == '/' && j > 0 && norm[j - 1] == '/') continue;
        norm[j++] = c;
    }
    while (j > 0 && norm[j - 1] == '/') j--;
    norm[j] = '\0';

    const char* rel = norm;
    if (_stricmp(rel, "/dev_bdvd") == 0 || _stricmp(rel, "/app_home") == 0 ||
        _stricmp(rel, "/host_root") == 0 || strcmp(rel, "/") == 0 || rel[0] == '\0') {
        return 0; /* root */
    }
    static const char* const prefixes[] = {
        "/dev_hdd0/game/BCUS01089_R/USRDIR/",
        "/dev_bdvd/", "/app_home/", "/host_root/", "app_home/", "dev_bdvd/"
    };
    for (size_t p = 0; p < sizeof(prefixes) / sizeof(prefixes[0]); p++) {
        size_t plen = strlen(prefixes[p]);
        if (_strnicmp(rel, prefixes[p], plen) == 0) {
            rel += plen;
            break;
        }
    }
    while (rel[0] == '/') rel++;

    int idx = find_entry_by_path(rel);
    if (idx >= 0) return idx;

    char cand[320];
    if (_strnicmp(rel, "PS3_GAME/", 9) != 0 && _stricmp(rel, "PS3_GAME") != 0) {
        snprintf(cand, sizeof(cand), "PS3_GAME/%s", rel);
        idx = find_entry_by_path(cand);
        if (idx >= 0) return idx;

        if (_strnicmp(rel, "USRDIR/", 7) != 0 && _stricmp(rel, "USRDIR") != 0) {
            snprintf(cand, sizeof(cand), "PS3_GAME/USRDIR/%s", rel);
            idx = find_entry_by_path(cand);
            if (idx >= 0) return idx;
        }
    }
    return -1;
}

/* Use the same read-only Game Data fallback for folder and ISO launches.
 * The filesystem HLE calls this only after trying the installed file. */
static int folder_wad_path(const char* guest_path, char* out, size_t cap) {
    static const char prefix[] = "/dev_hdd0/game/BCUS01089_R/USRDIR/";
    if (!guest_path || _strnicmp(guest_path, prefix, sizeof(prefix) - 1) != 0)
        return -1;
    const char* name = guest_path + sizeof(prefix) - 1;
    if (_stricmp(name, "MLBPS3_GD.WAD") && _stricmp(name, "MLBPS3_GD.WAD.HDR") &&
        _stricmp(name, "MLBPS3_EXT.WAD") && _stricmp(name, "MLBPS3_EXT.WAD.HDR"))
        return -1;
    const char* root = getenv("PS3_VFS_ROOT");
    if (!root || !*root) return -1;
    int len = snprintf(out, cap, "%s/PS3_GAME/USRDIR/%s", root, name);
    return len >= 0 && (size_t)len < cap ? 0 : -1;
}

int ps3_iso_stat(const char* guest_path, uint64_t* out_size, int* out_is_dir) {
    ensure_init();
    if (!s_active) {
        char path[1024];
        WIN32_FILE_ATTRIBUTE_DATA info;
        if (folder_wad_path(guest_path, path, sizeof(path)) != 0 ||
            !GetFileAttributesExA(path, GetFileExInfoStandard, &info) ||
            (info.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY))
            return -1;
        if (out_size) *out_size = ((uint64_t)info.nFileSizeHigh << 32) | info.nFileSizeLow;
        if (out_is_dir) *out_is_dir = 0;
        return 0;
    }
    int idx = resolve_guest_path(guest_path);
    if (idx < 0) return -1;
    if (out_size) *out_size = s_entries[idx].total_size;
    if (out_is_dir) *out_is_dir = s_entries[idx].is_dir;
    return 0;
}

int ps3_iso_open(const char* guest_path) {
    ensure_init();
    int idx = -1;
    FILE* folder_file = NULL;
    uint64_t folder_size = 0;
    if (s_active) {
        idx = resolve_guest_path(guest_path);
        if (idx < 0) return -1;
        if (s_entries[idx].is_dir) return -2;
    } else {
        char path[1024];
        if (folder_wad_path(guest_path, path, sizeof(path)) != 0) return -1;
        folder_file = fopen(path, "rb");
        if (!folder_file) return -1;
        LARGE_INTEGER size;
        if (!GetFileSizeEx((HANDLE)_get_osfhandle(_fileno(folder_file)), &size)) {
            fclose(folder_file);
            return -1;
        }
        folder_size = (uint64_t)size.QuadPart;
    }

    EnterCriticalSection(&s_lock);
    for (int i = 1; i < MAX_OPEN_FILES; i++) {
        if (!s_files[i].in_use) {
            s_files[i].in_use = 1;
            s_files[i].entry_idx = idx;
            s_files[i].folder_file = folder_file;
            s_files[i].folder_size = folder_size;
            LeaveCriticalSection(&s_lock);
            return i;
        }
    }
    LeaveCriticalSection(&s_lock);
    if (folder_file) fclose(folder_file);
    return -1;
}

void ps3_iso_close(int iso_handle) {
    if (iso_handle <= 0 || iso_handle >= MAX_OPEN_FILES) return;
    EnterCriticalSection(&s_lock);
    if (s_files[iso_handle].folder_file) fclose(s_files[iso_handle].folder_file);
    s_files[iso_handle].folder_file = NULL;
    s_files[iso_handle].in_use = 0;
    s_files[iso_handle].entry_idx = -1;
    LeaveCriticalSection(&s_lock);
}

int64_t ps3_iso_size(int iso_handle) {
    if (s_init_state != 2 || iso_handle <= 0 || iso_handle >= MAX_OPEN_FILES) return -1;
    EnterCriticalSection(&s_lock);
    const IsoFileSlot* file = &s_files[iso_handle];
    int64_t size = -1;
    if (file->in_use)
        size = file->folder_file ? (int64_t)file->folder_size
                                 : (int64_t)s_entries[file->entry_idx].total_size;
    LeaveCriticalSection(&s_lock);
    return size;
}

int64_t ps3_iso_pread(int iso_handle, uint64_t offset, void* dst, uint64_t nbytes) {
    if (s_init_state != 2 || iso_handle <= 0 || iso_handle >= MAX_OPEN_FILES) return -1;
    EnterCriticalSection(&s_lock);
    const IsoFileSlot* file = &s_files[iso_handle];
    if (!file->in_use) {
        LeaveCriticalSection(&s_lock);
        return -1;
    }
    uint64_t size = file->folder_file ? file->folder_size
                                      : s_entries[file->entry_idx].total_size;
    if (offset >= size || nbytes == 0) {
        LeaveCriticalSection(&s_lock);
        return 0;
    }
    if (nbytes > size - offset) nbytes = size - offset;
    if (file->folder_file) {
        int64_t result = -1;
        if (_fseeki64(file->folder_file, (int64_t)offset, SEEK_SET) == 0) {
            size_t read_count = fread(dst, 1, (size_t)nbytes, file->folder_file);
            if (read_count != 0 || !ferror(file->folder_file)) result = (int64_t)read_count;
        }
        LeaveCriticalSection(&s_lock);
        return result;
    }
    const IsoEntry* e = &s_entries[file->entry_idx];

    uint8_t* out = (uint8_t*)dst;
    uint64_t done = 0;
    uint64_t cur = offset;

    while (done < nbytes) {
        /* Locate extent containing `cur` */
        uint64_t ext_base = 0;
        int found = -1;
        for (int i = 0; i < e->num_extents; i++) {
            uint64_t esz = e->extents[i].size;
            if (cur >= ext_base && cur < ext_base + esz) {
                found = i;
                break;
            }
            ext_base += esz;
        }
        if (found < 0) break;

        uint64_t in_ext = cur - ext_base;
        uint32_t lba = e->extents[found].lba + (uint32_t)(in_ext / SECTOR_SIZE);
        uint32_t sec_off = (uint32_t)(in_ext % SECTOR_SIZE);
        uint64_t ext_rem = e->extents[found].size - in_ext;

        uint32_t block_lba = lba & ~(BLOCK_SECTORS - 1u);
        uint32_t sec_in_block = lba - block_lba;
        int slot = get_decrypted_block(block_lba);
        if (slot < 0 || sec_in_block >= s_cache_meta[slot].valid_sectors) {
            LeaveCriticalSection(&s_lock);
            return done > 0 ? (int64_t)done : -1;
        }
        uint64_t blk_off = (uint64_t)sec_in_block * SECTOR_SIZE + sec_off;
        uint64_t blk_rem = (uint64_t)s_cache_meta[slot].valid_sectors * SECTOR_SIZE - blk_off;
        uint64_t chunk = blk_rem;
        if (chunk > ext_rem) chunk = ext_rem;
        if (chunk > nbytes - done) chunk = nbytes - done;

        memcpy(out + done, s_cache_data + (size_t)slot * BLOCK_BYTES + blk_off, (size_t)chunk);
        done += chunk;
        cur += chunk;
    }
    LeaveCriticalSection(&s_lock);
    return (int64_t)done;
}

int ps3_iso_opendir(const char* guest_path) {
    ensure_init();
    if (!s_active) return -1;
    int idx = resolve_guest_path(guest_path);
    if (idx < 0 || !s_entries[idx].is_dir) return -1;

    EnterCriticalSection(&s_lock);
    for (int i = 1; i < MAX_OPEN_DIRS; i++) {
        if (!s_dirs[i].in_use) {
            s_dirs[i].in_use = 1;
            s_dirs[i].dir_entry_idx = idx;
            s_dirs[i].next_scan_idx = 0;
            s_dirs[i].dot_phase = 0;
            LeaveCriticalSection(&s_lock);
            return i;
        }
    }
    LeaveCriticalSection(&s_lock);
    return -1;
}

int ps3_iso_readdir(int dir_handle, char* out_name, size_t cap, int* out_is_dir, uint64_t* out_size) {
    if (dir_handle <= 0 || dir_handle >= MAX_OPEN_DIRS || !s_dirs[dir_handle].in_use)
        return -1;

    EnterCriticalSection(&s_lock);
    IsoDirSlot* d = &s_dirs[dir_handle];
    if (d->dot_phase == 0) {
        d->dot_phase = 1;
        snprintf(out_name, cap, ".");
        if (out_is_dir) *out_is_dir = 1;
        if (out_size) *out_size = 0;
        LeaveCriticalSection(&s_lock);
        return 1;
    }
    if (d->dot_phase == 1) {
        d->dot_phase = 2;
        snprintf(out_name, cap, "..");
        if (out_is_dir) *out_is_dir = 1;
        if (out_size) *out_size = 0;
        LeaveCriticalSection(&s_lock);
        return 1;
    }

    while (d->next_scan_idx < s_entry_count) {
        int idx = d->next_scan_idx++;
        if (s_entries[idx].parent_idx == d->dir_entry_idx) {
            snprintf(out_name, cap, "%s", s_entries[idx].name);
            if (out_is_dir) *out_is_dir = s_entries[idx].is_dir;
            if (out_size) *out_size = s_entries[idx].total_size;
            LeaveCriticalSection(&s_lock);
            return 1;
        }
    }
    LeaveCriticalSection(&s_lock);
    return 0;
}

void ps3_iso_closedir(int dir_handle) {
    if (dir_handle <= 0 || dir_handle >= MAX_OPEN_DIRS) return;
    EnterCriticalSection(&s_lock);
    s_dirs[dir_handle].in_use = 0;
    LeaveCriticalSection(&s_lock);
}

#else
/* Non-Windows stub */
int ps3_iso_init(const char* iso_path, const char* dkey_hex) { (void)iso_path; (void)dkey_hex; return -1; }
int ps3_iso_is_active(void) { return 0; }
int ps3_iso_stat(const char* guest_path, uint64_t* out_size, int* out_is_dir) { (void)guest_path; (void)out_size; (void)out_is_dir; return -1; }
int ps3_iso_open(const char* guest_path) { (void)guest_path; return -1; }
void ps3_iso_close(int iso_handle) { (void)iso_handle; }
int64_t ps3_iso_size(int iso_handle) { (void)iso_handle; return -1; }
int64_t ps3_iso_pread(int iso_handle, uint64_t offset, void* dst, uint64_t nbytes) { (void)iso_handle; (void)offset; (void)dst; (void)nbytes; return -1; }
int ps3_iso_opendir(const char* guest_path) { (void)guest_path; return -1; }
int ps3_iso_readdir(int dir_handle, char* out_name, size_t cap, int* out_is_dir, uint64_t* out_size) { (void)dir_handle; (void)out_name; (void)cap; (void)out_is_dir; (void)out_size; return -1; }
void ps3_iso_closedir(int dir_handle) { (void)dir_handle; }
#endif
