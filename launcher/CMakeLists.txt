cmake_minimum_required(VERSION 3.20)
project(MLB16Launcher VERSION 1.0.0 LANGUAGES C CXX RC)

# Standalone, Windows-only GUI launcher. It does not link against the runtime
# or the ps3recomp toolkit:
#   cmake -S launcher -B build_launcher -G Ninja
#   cmake --build build_launcher
set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

# iso_vfs.c is the runtime's own ISO reader, reused as-is (read-only) to pull EBOOT.BIN out of the ISO.
set_source_files_properties(launcher.rc PROPERTIES OBJECT_DEPENDS "${CMAKE_CURRENT_SOURCE_DIR}/assets/background.jpg")
set_source_files_properties(../app_icon.rc PROPERTIES OBJECT_DEPENDS "${CMAKE_CURRENT_SOURCE_DIR}/assets/app.ico")
add_executable(MLB16Launcher WIN32 main.cpp launcher.rc ../app_icon.rc ../iso_vfs.c)
target_include_directories(MLB16Launcher PRIVATE "${CMAKE_CURRENT_SOURCE_DIR}/..")
target_compile_definitions(MLB16Launcher PRIVATE UNICODE _UNICODE WINVER=0x0A00 _WIN32_WINNT=0x0A00)
target_link_libraries(MLB16Launcher PRIVATE gdiplus ole32 shell32 shlwapi dwmapi bcrypt user32 gdi32 advapi32 ws2_32)
if(MSVC)
    target_compile_options(MLB16Launcher PRIVATE /W3 /utf-8)
endif()
