# BCUS01089 01.00 gates RTTS equipment availability on CInventoryItem::quantity != 0
# across three functions:
#   - func_001942B8 (ppu_recomp_011.cpp): builds PE_DATA_SLOT_0..12 for the view
#   - func_00194D5C (ppu_recomp_011.cpp): RttsEquipment_EquipSelection
#   - func_00C61178 (ppu_recomp_117.cpp): CRttsPlayerEquipment::ValidateEquippedItems
# Also guards CInventoryManager against empty INV_%s caches:
#   - func_0098F798 (ppu_recomp_087.cpp): fall back to FRONTEND\item_data_client.xml
#   - func_0098FA34 (ppu_recomp_087.cpp): skip SaveInventory when inventory is empty
# Apply UnlockScope to build-local copies, preserving the lifter output.

macro(mlb16_replace_unique source_var needle replacement file_path)
    string(FIND "${${source_var}}" "${needle}" _first)
    string(FIND "${${source_var}}" "${needle}" _last REVERSE)
    if(_first LESS 0 OR NOT _first EQUAL _last)
        message(FATAL_ERROR "Expected exactly one match for anchor in ${file_path}: ${needle}")
    endif()
    string(REPLACE "${needle}" "${replacement}" ${source_var} "${${source_var}}")
endmacro()

function(mlb16_rtts_equipment_view input output)
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${input}")
    file(READ "${input}" source)

    set(entry_list "void func_001942B8(ppu_context* ctx) {\n    PPU_MM_SNAP")
    mlb16_replace_unique(source "${entry_list}"
        "${entry_list}\n    mlb16_rtts_equip::UnlockScope _rtts_eq_scope(ctx, \"slot_list\");"
        "${input}")

    set(entry_equip "void func_00194D5C(ppu_context* ctx) {\n    PPU_MM_SNAP")
    mlb16_replace_unique(source "${entry_equip}"
        "${entry_equip}\n    mlb16_rtts_equip::UnlockScope _rtts_eq_scope(ctx, \"equip_selection\");"
        "${input}")

    file(GENERATE OUTPUT "${output}" CONTENT "#include \"src/rtts_equipment.h\"\n${source}")
    list(REMOVE_ITEM PPU_SOURCES "${input}")
    list(APPEND PPU_SOURCES "${output}")
    set(PPU_SOURCES "${PPU_SOURCES}" PARENT_SCOPE)
endfunction()

function(mlb16_rtts_equipment_validate input output)
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${input}")
    file(READ "${input}" source)

    # Declare before any goto (loc_00C6124C) to keep C++ initialization valid.
    set(entry_val "void func_00C61178(ppu_context* ctx) {\n    PPU_MM_SNAP")
    mlb16_replace_unique(source "${entry_val}"
        "${entry_val}\n    mlb16_rtts_equip::UnlockScope _rtts_eq_scope;"
        "${input}")

    set(after_load "ctx->lr = 0x00C611BC; func_0098F798(ctx); DRAIN_TRAMPOLINE(ctx);")
    mlb16_replace_unique(source "${after_load}"
        "${after_load}\n        _rtts_eq_scope.activate(\"validate_equipped\");"
        "${input}")

    # Restore before SaveInventory/clear (func_0099004C) so INV_%s is never polluted.
    set(before_save "ctx->lr = 0x00C61248; func_0099004C(ctx); DRAIN_TRAMPOLINE(ctx);")
    mlb16_replace_unique(source "${before_save}"
        "_rtts_eq_scope.restore();\n        ${before_save}"
        "${input}")

    file(GENERATE OUTPUT "${output}" CONTENT "#include \"src/rtts_equipment.h\"\n${source}")
    list(REMOVE_ITEM PPU_SOURCES "${input}")
    list(APPEND PPU_SOURCES "${output}")
    set(PPU_SOURCES "${PPU_SOURCES}" PARENT_SCOPE)
endfunction()

function(mlb16_rtts_equipment_inventory input output)
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${input}")
    file(READ "${input}" source)

    set(after_cache_load "ctx->lr = 0x0098F84C; func_0098F578(ctx); DRAIN_TRAMPOLINE(ctx);")
    mlb16_replace_unique(source "${after_cache_load}"
        "${after_cache_load}\n        mlb16_rtts_equip::fallback_if_empty_cache(ctx);"
        "${input}")

    set(entry_save "void func_0098FA34(ppu_context* ctx) {\n    PPU_MM_SNAP")
    mlb16_replace_unique(source "${entry_save}"
        "${entry_save}\n    if (mlb16_rtts_equip::skip_empty_save(ctx)) return;"
        "${input}")

    file(GENERATE OUTPUT "${output}" CONTENT "#include \"src/rtts_equipment.h\"\n${source}")
    list(REMOVE_ITEM PPU_SOURCES "${input}")
    list(APPEND PPU_SOURCES "${output}")
    set(PPU_SOURCES "${PPU_SOURCES}" PARENT_SCOPE)
endfunction()

mlb16_rtts_equipment_view("${RECOMP_DIR}/ppu_recomp_011.cpp"
                          "${CMAKE_CURRENT_BINARY_DIR}/ppu_rtts_equipment_view.cpp")
mlb16_rtts_equipment_inventory("${RECOMP_DIR}/ppu_recomp_087.cpp"
                               "${CMAKE_CURRENT_BINARY_DIR}/ppu_rtts_equipment_inventory.cpp")
mlb16_rtts_equipment_validate("${RECOMP_DIR}/ppu_recomp_117.cpp"
                              "${CMAKE_CURRENT_BINARY_DIR}/ppu_rtts_equipment_validate.cpp")
