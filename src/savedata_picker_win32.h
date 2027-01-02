#pragma once

#include "cellSaveData.h"

#ifdef __cplusplus
extern "C" {
#endif

int mlb16_savedata_picker_win32(
    int mode,
    const char* save_root,
    const char* prefix,
    const CellSaveDataPickerItem* items,
    u32 item_count,
    const char* new_dir_name,
    const char* new_title,
    char out_selected_dir[CELL_SAVEDATA_DIRNAME_SIZE],
    int* out_refresh_requested);

#ifdef __cplusplus
}
#endif
