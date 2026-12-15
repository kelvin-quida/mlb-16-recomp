@echo off
setlocal
pushd "%~dp0" || exit /b 1

if not exist "build\MLB16Recomp.exe" (
    echo Executavel ausente. Compile o MLB16Recomp primeiro.
    pause
    popd
    exit /b 1
)

"build\MLB16Recomp.exe" --edge-hle on %*
set "game_exit=%errorlevel%"
if not "%game_exit%"=="0" pause
popd
exit /b %game_exit%