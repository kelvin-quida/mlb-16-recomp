# BCUS01089 01.00 advances team->0x58 before emitting event 0xC9 (PA_END),
# causing func_00B09768 (Dynamic Difficulty update) to inspect the next (CPU)
# teammate instead of the locked RTTS batter. Apply the fix to a build-local
# copy, preserving the lifter output.
function(mlb16_dynamic_difficulty input output)
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${input}")
    file(READ "${input}" source)
    set(entry "void func_00B09768(ppu_context* ctx) {\n    PPU_MM_SNAP")
    string(FIND "${source}" "${entry}" first)
    string(FIND "${source}" "${entry}" last REVERSE)
    if(first LESS 0 OR NOT first EQUAL last)
        message(FATAL_ERROR "Expected one func_00B09768 entry in ${input}. Verify the 01.00 translation.")
    endif()
    string(REPLACE "${entry}" "${entry}\n    mlb16_dd::PrevBatterScope _dd_scope(ctx);" source "${source}")
    file(GENERATE OUTPUT "${output}" CONTENT "#include \"src/dynamic_difficulty.h\"\n${source}")
    list(REMOVE_ITEM PPU_SOURCES "${input}")
    list(APPEND PPU_SOURCES "${output}")
    set(PPU_SOURCES "${PPU_SOURCES}" PARENT_SCOPE)
endfunction()

mlb16_dynamic_difficulty("${RECOMP_DIR}/ppu_recomp_102.cpp"
                         "${CMAKE_CURRENT_BINARY_DIR}/ppu_dynamic_difficulty.cpp")
