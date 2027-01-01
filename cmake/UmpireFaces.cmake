# BCUS01089 01.00 initializes umpire IDs 0..19 at 0x820B40. Both
# high-resolution loaders use the ID only to format ump_%02d paths.
# Match each field load and comparison, never unrelated limits of 16.
function(mlb16_umpire_faces input output)
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${input}")
    file(READ "${input}" source)
    foreach(base IN ITEMS 29 31)
        # 0x854D20 (AO) and 0x855254 (color and normal).
        set(prefix "ctx->gpr[29] = vm_read32(ctx->gpr[${base}] + 0x38C);
        ctx->gpr[29] = (int64_t)(int32_t)ctx->gpr[29];
        { int64_t a = (int32_t)ctx->gpr[29]; int64_t b = (int64_t)")
        set(old "${prefix}0x10;")
        string(FIND "${source}" "${old}" first)
        string(FIND "${source}" "${old}" last REVERSE)
        if(first LESS 0 OR NOT first EQUAL last)
            message(FATAL_ERROR "Expected one umpire texture check for r${base} in ${input}. Verify the 01.00 translation.")
        endif()
        string(REPLACE "${old}" "${prefix}mlb16_faces::limit((int32_t)ctx->gpr[29], ${base});" source "${source}")
    endforeach()
    file(GENERATE OUTPUT "${output}" CONTENT "#include \"src/umpire_faces.h\"\n${source}")
    list(REMOVE_ITEM PPU_SOURCES "${input}")
    list(APPEND PPU_SOURCES "${output}")
    set(PPU_SOURCES "${PPU_SOURCES}" PARENT_SCOPE)
endfunction()

mlb16_umpire_faces("${RECOMP_DIR}/ppu_recomp_076.cpp"
                   "${CMAKE_CURRENT_BINARY_DIR}/ppu_umpire_faces.cpp")

# Override only the visual model argument at the umpire constructor.
set(umpire_input "${RECOMP_DIR}/ppu_recomp_074.cpp")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${umpire_input}")
file(READ "${umpire_input}" umpire_source)
set(entry "void func_00820B1C(ppu_context* ctx) {\n    PPU_MM_SNAP")
string(FIND "${umpire_source}" "${entry}" entry_pos)
if(entry_pos LESS 0)
    message(FATAL_ERROR "Missing BCUS01089 01.00 umpire constructor")
endif()
string(REPLACE "${entry}" "${entry}\n    ctx->gpr[4] = mlb16_faces::model(ctx->gpr[4]);" umpire_source "${umpire_source}")
file(GENERATE OUTPUT "${CMAKE_CURRENT_BINARY_DIR}/ppu_umpire_model.cpp"
     CONTENT "#include \"src/umpire_faces.h\"\n${umpire_source}")
list(REMOVE_ITEM PPU_SOURCES "${umpire_input}")
list(APPEND PPU_SOURCES "${CMAKE_CURRENT_BINARY_DIR}/ppu_umpire_model.cpp")
unset(umpire_source)
