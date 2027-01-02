cmake_minimum_required(VERSION 3.20)
project(MLB16Recomp VERSION 0.5.2 LANGUAGES C CXX)

if(NOT WIN32 OR NOT CMAKE_CXX_COMPILER_ID STREQUAL "Clang" OR NOT MSVC)
    message(FATAL_ERROR "Build with Windows clang-cl for the D3D12 and SPU runtime.")
endif()
enable_language(RC)

set(CMAKE_C_STANDARD 17)
set(CMAKE_C_STANDARD_REQUIRED ON)
set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
option(MLB16_SPU_E92C "Experimental Edge word fill" OFF)
option(MLB16_SPU_DISPATCH "SPU indirect dispatch cache" ON)
option(MLB16_LIGHTING_READBACK "Experimental contiguous ARGB lighting readback" OFF)

set(PS3RECOMP_DIR "${CMAKE_CURRENT_SOURCE_DIR}/ps3recomp" CACHE PATH
    "Path to the shared ps3recomp fork")
set(RECOMP_DIR "${CMAKE_CURRENT_SOURCE_DIR}/recompiled" CACHE PATH
    "Directory containing the translated MLB 16 01.00 PPU code")
set(SPU_DIR "${CMAKE_CURRENT_SOURCE_DIR}/spu" CACHE PATH
    "Directory containing the translated MLB 16 01.00 SPU code")
set(HLE_NID_TABLE "${CMAKE_CURRENT_SOURCE_DIR}/generated/ppu_hle_nids.cpp" CACHE FILEPATH
    "Registration unit produced by gen_hle_nids.py --all")
option(MLB16_FAST_SPU "Use the MLB 15 SPU fast floating-point path (requires AVX2 and FMA)" ON)
option(MLB16_FAST_PPU "Compile recompiled PPU code with /O2 and PPU_FAST_FP (long full rebuild)" OFF)
option(MLB16_PROFILE_SYMBOLS "Emit PDB and linker MAP for CPU/basic-block profiling" OFF)

foreach(required IN ITEMS "${PS3RECOMP_DIR}/CMakeLists.txt" "${RECOMP_DIR}/ppu_recomp.h"
        "${SPU_DIR}/sources.cmake" "${SPU_DIR}/wws/register.c"
        "${SPU_DIR}/jobs/jobmod_start/spu_recomp.c"
        "${SPU_DIR}/jobs/jobmods_register.c" "${SPU_DIR}/jobs/jobmods_signatures.c" "${HLE_NID_TABLE}")
    if(NOT EXISTS "${required}")
        message(FATAL_ERROR "Missing build input: ${required}. See the Building section in README.md.")
    endif()
endforeach()

file(GLOB PPU_SOURCES CONFIGURE_DEPENDS "${RECOMP_DIR}/*.c" "${RECOMP_DIR}/*.cpp")
# Apply the 01.00 umpire fix to a build-local copy, preserving the lifter output.
include(cmake/UmpireFaces.cmake)
# Apply the 01.00 RTTS batting Dynamic Difficulty fix to a build-local copy.
include(cmake/DynamicDifficulty.cmake)
# Unlock all RTTS equipment items in build-local copies, preserving the lifter output.
include(cmake/RttsEquipment.cmake)
include("${SPU_DIR}/sources.cmake")
file(GLOB SPU_JOB_SOURCES CONFIGURE_DEPENDS "${SPU_DIR}/jobs/jobmod_*/spu_recomp.c")
list(APPEND SPU_GENERATED_SOURCES
    ${SPU_JOB_SOURCES}
    "${SPU_DIR}/wws/wws_policy/spu_recomp.c"
    "${SPU_DIR}/wws/register.c"
    "${SPU_DIR}/jobs/jobmods_register.c"
    "${SPU_DIR}/jobs/jobmods_signatures.c"
    "${PS3RECOMP_DIR}/runtime/spu/spu_dispatch_mt.c")
set_source_files_properties(${PPU_SOURCES} PROPERTIES COMPILE_OPTIONS "/w;/bigobj")
if(MLB16_FAST_PPU)
    set_property(SOURCE ${PPU_SOURCES} APPEND PROPERTY COMPILE_DEFINITIONS PPU_FAST_FP)
    set_property(SOURCE ${PPU_SOURCES} APPEND PROPERTY COMPILE_OPTIONS /O2 /clang:-mavx2 /clang:-mfma)
endif()
set(ONLINE_HLE_SOURCES src/online/mlb16_online.cpp)

set(MLB16_HOST_HOT_SOURCES
    main.cpp
    iso_vfs.c
    stubs.cpp
    port_extension.cpp
    src/savedata_picker_win32.cpp
    ${ONLINE_HLE_SOURCES}
    "${PS3RECOMP_DIR}/runtime/ppu/ppu_loader.cpp"
    "${PS3RECOMP_DIR}/runtime/ppu/ppu_hle.cpp"
    "${PS3RECOMP_DIR}/runtime/ppu/ppu_fs.cpp"
    "${PS3RECOMP_DIR}/runtime/ppu/ppu_sysprx.cpp"
    "${HLE_NID_TABLE}")
set_source_files_properties(${MLB16_HOST_HOT_SOURCES} PROPERTIES COMPILE_OPTIONS "/O2")
set_source_files_properties(${SPU_GENERATED_SOURCES} PROPERTIES
    COMPILE_DEFINITIONS SPU_USE_DISPATCH_MT
    COMPILE_OPTIONS "/O2")
if(MLB16_FAST_SPU)
    set_property(SOURCE ${SPU_GENERATED_SOURCES} APPEND PROPERTY COMPILE_DEFINITIONS SPU_FAST_FP)
    set_property(SOURCE ${SPU_GENERATED_SOURCES} APPEND PROPERTY COMPILE_OPTIONS /clang:-mavx2 /clang:-mfma)

    set(EDGE_JOB_SOURCE "${SPU_DIR}/jobs/jobmod_8985f4aa5d54_eF5B8/spu_recomp.c")
    if(NOT EXISTS "${EDGE_JOB_SOURCE}")
        message(FATAL_ERROR "Missing Edge geometry job. Regenerate SPU code with tools/build_spu.py.")
    endif()
    file(STRINGS "${EDGE_JOB_SOURCE}" EDGE_JOB_HOOK REGEX "^#ifdef MLB16_EDGE_HLE$" LIMIT_COUNT 1)
    if(NOT EDGE_JOB_HOOK)
        message(FATAL_ERROR "Missing Edge geometry hook. Regenerate SPU code with tools/build_spu.py.")
    endif()
    set_property(SOURCE "${EDGE_JOB_SOURCE}" APPEND PROPERTY COMPILE_DEFINITIONS MLB16_EDGE_HLE)
    if(MLB16_SPU_E92C)
        file(STRINGS "${EDGE_JOB_SOURCE}" EDGE_FILL REGEX "mlb16_edge_fill_prefix")
        if(NOT EDGE_FILL)
            message(FATAL_ERROR "Regenerate the E92C hook with tools/build_spu.py")
        endif()
        set_property(SOURCE "${EDGE_JOB_SOURCE}" APPEND PROPERTY COMPILE_DEFINITIONS MLB16_SPU_E92C)
    endif()
    set(EDGE_HLE_SOURCES src/spu/edge_hle.cpp src/spu/edge_hle_runtime.cpp)
    set_source_files_properties(${EDGE_HLE_SOURCES} PROPERTIES COMPILE_OPTIONS "/O2;/clang:-mavx2;/clang:-mfma")
endif()

set(PS3RECOMP_PAD_USE_SDL3 ON)
add_subdirectory("${PS3RECOMP_DIR}" "${CMAKE_CURRENT_BINARY_DIR}/ps3recomp_sdk" EXCLUDE_FROM_ALL)
if(MLB16_PROFILE_SYMBOLS)
    set_property(SOURCE ${MLB16_HOST_HOT_SOURCES} ${SPU_GENERATED_SOURCES} ${EDGE_HLE_SOURCES}
        APPEND PROPERTY COMPILE_OPTIONS "/Z7")
    target_compile_options(ps3recomp_runtime PRIVATE /Z7)
endif()
# Both MLB ports register the fixed-buffer WWS policy as image 1.
target_compile_definitions(ps3recomp_runtime PRIVATE PS3RECOMP_WWS_FIXED_POLICY_IMAGE=1)
if(MLB16_LIGHTING_READBACK)
    target_compile_definitions(ps3recomp_runtime PRIVATE MLB16_LIGHTING_READBACK=1)
endif()
if(MLB16_SPU_DISPATCH)
    target_compile_definitions(ps3recomp_runtime PRIVATE PS3RECOMP_SPU_DISPATCH_CACHE)
    set_property(SOURCE "${PS3RECOMP_DIR}/runtime/spu/spu_dispatch_mt.c" APPEND
        PROPERTY COMPILE_DEFINITIONS PS3RECOMP_SPU_DISPATCH_CACHE)
endif()
set_property(SOURCE "${PS3RECOMP_DIR}/runtime/spu/spu_dispatch_mt.c" APPEND
    PROPERTY COMPILE_DEFINITIONS PS3RECOMP_WWS_FIXED_POLICY_IMAGE=1)

set_source_files_properties(app_icon.rc PROPERTIES OBJECT_DEPENDS "${CMAKE_CURRENT_SOURCE_DIR}/launcher/assets/app.ico")
add_executable(MLB16Recomp
    app_icon.rc
    main.cpp
    iso_vfs.c
    stubs.cpp
    port_extension.cpp
    src/savedata_picker_win32.cpp
    "${PS3RECOMP_DIR}/runtime/ppu/ppu_loader.cpp"
    "${PS3RECOMP_DIR}/runtime/ppu/ppu_hle.cpp"
    "${PS3RECOMP_DIR}/runtime/ppu/ppu_fs.cpp"
    "${PS3RECOMP_DIR}/runtime/ppu/ppu_sysprx.cpp"
    "${HLE_NID_TABLE}"
    ${EDGE_HLE_SOURCES}
    ${ONLINE_HLE_SOURCES}
    ${PPU_SOURCES}
    ${SPU_GENERATED_SOURCES})

target_include_directories(MLB16Recomp PRIVATE
    "${CMAKE_CURRENT_SOURCE_DIR}"
    "${RECOMP_DIR}"
    "${PS3RECOMP_DIR}/runtime/ppu"
    "${PS3RECOMP_DIR}/runtime/spu"
    "${PS3RECOMP_DIR}/runtime/memory"
    "${PS3RECOMP_DIR}/runtime/syscalls"
    "${PS3RECOMP_DIR}/runtime/platform"
    "${PS3RECOMP_DIR}/libs/input"
    "${PS3RECOMP_DIR}/libs/system"
    "${PS3RECOMP_DIR}/libs/video")
target_compile_options(MLB16Recomp PRIVATE /clang:-fwrapv /clang:-fno-strict-aliasing)
if(MLB16_PROFILE_SYMBOLS)
    target_link_options(MLB16Recomp PRIVATE /DEBUG /MAP:MLB16Recomp.map)
endif()
target_link_libraries(MLB16Recomp PRIVATE ps3recomp_runtime bcrypt comdlg32 dbghelp dwmapi gdi32 gdiplus ole32 shell32 user32 winmm ws2_32)
