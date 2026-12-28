#ifndef MLB16_ISO_VFS_H
#define MLB16_ISO_VFS_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Initialize the Redump PS3 ISO VFS (idempotent).
 * Uses PS3_ISO_PATH / PS3_ISO_DKEY when no explicit values are provided.
 * Returns 0 on success, -1 if ISO not available. */
int ps3_iso_init(const char* iso_path, const char* dkey_hex);

/* Non-zero if an ISO image is currently mounted. */
int ps3_iso_is_active(void);

/* With no ISO mounted, stat/open also serve the Game Data WADs and their
 * headers directly from PS3_VFS_ROOT/PS3_GAME/USRDIR, read-only. */
/* Returns 0 on hit, -1 on miss. */
int ps3_iso_stat(const char* guest_path, uint64_t* out_size, int* out_is_dir);

/* Returns handle >= 1 on success, -2 if directory, -1 if not found. */
int ps3_iso_open(const char* guest_path);
void ps3_iso_close(int iso_handle);
int64_t ps3_iso_size(int iso_handle);
int64_t ps3_iso_pread(int iso_handle, uint64_t offset, void* dst, uint64_t nbytes);

/* Directory enumeration inside the ISO. */
int ps3_iso_opendir(const char* guest_path);
/* Returns 1 if entry written, 0 if end-of-directory, -1 on error. */
int ps3_iso_readdir(int dir_handle, char* out_name, size_t cap, int* out_is_dir, uint64_t* out_size);
void ps3_iso_closedir(int dir_handle);

#ifdef __cplusplus
}
#endif

#endif /* MLB16_ISO_VFS_H */
