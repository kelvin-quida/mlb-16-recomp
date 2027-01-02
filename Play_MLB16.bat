@echo off
setlocal EnableExtensions
pushd "%~dp0" || exit /b 1

title MLB 16 Recomp - Launcher Padrao

REM --- Detectar automaticamente a build mais recente ---
set "GAME_EXE="
set "GAME_DATE="
for /f "usebackq tokens=1,2 delims=|" %%A in (`powershell -NoProfile -Command "$c = @(); if (Test-Path 'build\MLB16Recomp.exe') { $c += Get-Item 'build\MLB16Recomp.exe' }; if (Test-Path 'build\logo-fix\MLB16Recomp.exe') { $c += Get-Item 'build\logo-fix\MLB16Recomp.exe' }; Get-ChildItem -Path 'dist' -Filter 'MLB16Recomp.exe' -Recurse -ErrorAction SilentlyContinue | ForEach-Object { $c += $_ }; $best = $c | Sort-Object LastWriteTime -Descending | Select-Object -First 1; if ($best) { Write-Output ($best.FullName + '|' + $best.LastWriteTime.ToString('yyyy-MM-dd HH:mm:ss')) }"`) do (
    set "GAME_EXE=%%A"
    set "GAME_DATE=%%B"
)

if not defined GAME_EXE (
    echo [ERRO] Nenhum MLB16Recomp.exe encontrado em build\ ou dist\.
    echo Compile o projeto primeiro.
    pause
    popd
    exit /b 1
)

REM --- Configuracoes padrao ---
set "FPS_MODE=unlocked"
set "FPS_LABEL=Sem limite (Unlocked + VSync Off)"

set "WIN_MODE=windowed"
set "WIN_LABEL=Janela (Windowed)"

set "RES_MODE=1080p"

set "ANISO_MODE=8"

set "EDGE_MODE=on"

set "DOF_MODE=0"
set "DOF_LABEL=Off (padrao, mais nitido)"

set "STATS_MODE=0"
set "STATS_LABEL=Off"

set "MSAA_MODE=4x"
set "MSAA_ARG=4"

set "SMAA_MODE=on"
set "SMAA_ARG=smaa"

:MENU
cls
echo ============================================================
echo   MLB The Show 16 Recomp - Launcher Padrao
echo ============================================================
echo   Build : %GAME_EXE%
echo   Data  : %GAME_DATE%
echo ------------------------------------------------------------
echo   [1] FPS / VSync       : %FPS_LABEL%
echo   [2] Modo de janela    : %WIN_LABEL%
echo   [3] Resolucao         : %RES_MODE%
echo   [4] Filtro Aniso      : %ANISO_MODE%x
echo   [5] Native Edge HLE   : %EDGE_MODE%
echo   [6] Depth of Field    : %DOF_LABEL%
echo   [7] Edge HLE Stats    : %STATS_LABEL%
echo   [8] MSAA (cena 3D)    : %MSAA_MODE%
echo   [9] SMAA (pos-proc)   : %SMAA_MODE%
echo ------------------------------------------------------------
echo   [Enter] Iniciar jogo
echo   [Q]     Sair
echo ============================================================
set "OPT="
set /p "OPT=Escolha uma opcao: "

if not defined OPT goto LAUNCH
if /I "%OPT%"=="Q" goto END
if "%OPT%"=="1" goto CYCLE_FPS
if "%OPT%"=="2" goto CYCLE_WIN
if "%OPT%"=="3" goto CYCLE_RES
if "%OPT%"=="4" goto CYCLE_ANISO
if "%OPT%"=="5" goto CYCLE_EDGE
if "%OPT%"=="6" goto CYCLE_DOF
if "%OPT%"=="7" goto CYCLE_STATS
if "%OPT%"=="8" goto CYCLE_MSAA
if "%OPT%"=="9" goto CYCLE_SMAA
goto MENU

:CYCLE_FPS
if "%FPS_MODE%"=="unlocked" (
    set "FPS_MODE=vsync_on"
    set "FPS_LABEL=60 FPS (VSync On)"
) else if "%FPS_MODE%"=="vsync_on" (
    set "FPS_MODE=vsync_off"
    set "FPS_LABEL=60 FPS (VSync Off + Adaptive)"
) else (
    set "FPS_MODE=unlocked"
    set "FPS_LABEL=Sem limite (Unlocked + VSync Off)"
)
goto MENU

:CYCLE_WIN
if "%WIN_MODE%"=="windowed" (
    set "WIN_MODE=fullscreen"
    set "WIN_LABEL=Tela cheia sem bordas (Fullscreen)"
) else (
    set "WIN_MODE=windowed"
    set "WIN_LABEL=Janela (Windowed)"
)
goto MENU

:CYCLE_RES
if "%RES_MODE%"=="720p" (
    set "RES_MODE=900p"
) else if "%RES_MODE%"=="900p" (
    set "RES_MODE=1080p"
) else if "%RES_MODE%"=="1080p" (
    set "RES_MODE=1440p"
) else if "%RES_MODE%"=="1440p" (
    set "RES_MODE=4k"
) else (
    set "RES_MODE=720p"
)
goto MENU

:CYCLE_ANISO
if "%ANISO_MODE%"=="0" (
    set "ANISO_MODE=2"
) else if "%ANISO_MODE%"=="2" (
    set "ANISO_MODE=4"
) else if "%ANISO_MODE%"=="4" (
    set "ANISO_MODE=8"
) else if "%ANISO_MODE%"=="8" (
    set "ANISO_MODE=16"
) else (
    set "ANISO_MODE=0"
)
goto MENU

:CYCLE_EDGE
if "%EDGE_MODE%"=="on" (
    set "EDGE_MODE=off"
) else (
    set "EDGE_MODE=on"
)
goto MENU

:CYCLE_DOF
if "%DOF_MODE%"=="0" (
    set "DOF_MODE=1"
    set "DOF_LABEL=On (blur original)"
) else (
    set "DOF_MODE=0"
    set "DOF_LABEL=Off (padrao, mais nitido)"
)
goto MENU

:CYCLE_STATS
if "%STATS_MODE%"=="0" (
    set "STATS_MODE=1"
    set "STATS_LABEL=On"
) else (
    set "STATS_MODE=0"
    set "STATS_LABEL=Off"
)
goto MENU

:CYCLE_MSAA
if "%MSAA_MODE%"=="off" (
    set "MSAA_MODE=2x"
    set "MSAA_ARG=2"
) else if "%MSAA_MODE%"=="2x" (
    set "MSAA_MODE=4x"
    set "MSAA_ARG=4"
) else (
    set "MSAA_MODE=off"
    set "MSAA_ARG=0"
)
goto MENU

:CYCLE_SMAA
if "%SMAA_MODE%"=="on" (
    set "SMAA_MODE=off"
    set "SMAA_ARG=off"
) else (
    set "SMAA_MODE=on"
    set "SMAA_ARG=smaa"
)
goto MENU

:LAUNCH
set "ARGS=--%WIN_MODE% --resolution=%RES_MODE% --aniso=%ANISO_MODE% --edge-hle=%EDGE_MODE% --msaa=%MSAA_ARG% --aa=%SMAA_ARG%"

if "%FPS_MODE%"=="unlocked" (
    set "ARGS=%ARGS% --unlock-fps"
) else if "%FPS_MODE%"=="vsync_on" (
    set "ARGS=%ARGS% --vsync=on"
) else if "%FPS_MODE%"=="vsync_off" (
    set "ARGS=%ARGS% --vsync=off --flip-pacing=adaptive"
)

if "%DOF_MODE%"=="1" (
    set "MLB16_DEPTH_OF_FIELD=1"
) else (
    set "MLB16_DEPTH_OF_FIELD="
)

if "%STATS_MODE%"=="1" (
    set "EDGE_HLE_STATS=1"
) else (
    set "EDGE_HLE_STATS="
)

cls
echo Iniciando: "%GAME_EXE%"
echo Argumentos: %ARGS% %*
echo.
"%GAME_EXE%" %ARGS% %*
set "GAME_EXIT=%errorlevel%"
if not "%GAME_EXIT%"=="0" (
    echo.
    echo [AVISO] O jogo encerrou com codigo %GAME_EXIT%.
    pause
)
popd
exit /b %GAME_EXIT%

:END
popd
exit /b 0
