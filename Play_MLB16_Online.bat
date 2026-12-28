@echo off
setlocal
cd /d "%~dp0"
set "ROOT=%CD%"
set "SERVER_PORT=10218"
set "PROFILE=player"

echo ========================================================
echo  MLB 16: The Show (BCUS01089) - Online Local Server
echo ========================================================
echo  Endpoint: http://127.0.0.1:%SERVER_PORT%
echo  Perfil:   server\profiles\%PROFILE%.json
echo ========================================================
echo.

powershell -NoProfile -Command "try { Invoke-WebRequest -UseBasicParsing -TimeoutSec 1 http://127.0.0.1:%SERVER_PORT%/health | Out-Null; exit 0 } catch { exit 1 }"
if not errorlevel 1 goto :server_already_running

set "PY_EXE="
set "PY_CLI_FLAG="
set "PY_PS_PREFIX="
where python >nul 2>&1
if not errorlevel 1 set "PY_EXE=python"
if defined PY_EXE goto :start_server

where py >nul 2>&1
if not errorlevel 1 set "PY_EXE=py"
if defined PY_EXE set "PY_CLI_FLAG=-3"
if defined PY_EXE set "PY_PS_PREFIX='-3',"
if defined PY_EXE goto :start_server

echo ERRO: Python 3 nao encontrado no PATH.
echo Instale o Python 3.10+ ou adicione ao PATH e tente novamente.
pause
exit /b 1

:server_already_running
echo Servidor local ja esta rodando na porta %SERVER_PORT%.
goto :launch_game

:start_server
if exist "%ROOT%\server\content\live_roster.zip" if exist "%ROOT%\server\content\item_data_client.xml" goto :launch_server_proc
set "CAN_EXTRACT=0"
if exist "%ROOT%\mlb16_config.ini" set "CAN_EXTRACT=1"
if exist "%ROOT%\build\mlb16_config.ini" set "CAN_EXTRACT=1"
if exist "%ROOT%\vfs\PS3_GAME\USRDIR\MLBPS3_GD.WAD" set "CAN_EXTRACT=1"
if exist "%APPDATA%\MLB16Launcher\launcher.ini" set "CAN_EXTRACT=1"
if "%CAN_EXTRACT%"=="0" goto :launch_server_proc
echo Extraindo rosters locais, itens e services.xml do disco...
"%PY_EXE%" %PY_CLI_FLAG% -B server\extract_disc_assets.py
if errorlevel 1 echo AVISO: Falha ao extrair assets do disco; continuando sem live_roster.zip.

:launch_server_proc
echo Iniciando servidor local em nova janela...
powershell -NoProfile -Command "Start-Process -FilePath '%PY_EXE%' -ArgumentList @(%PY_PS_PREFIX%'-B','server\server.py','--port','%SERVER_PORT%','--profile','%PROFILE%','--verbose') -WorkingDirectory '%ROOT%'"
if errorlevel 1 goto :server_warn
set "WAIT_TRIES=0"

:wait_loop
set /a WAIT_TRIES+=1
powershell -NoProfile -Command "try { Invoke-WebRequest -UseBasicParsing -TimeoutSec 1 http://127.0.0.1:%SERVER_PORT%/health | Out-Null; exit 0 } catch { exit 1 }"
if not errorlevel 1 goto :server_ready
if %WAIT_TRIES% geq 20 goto :server_warn
ping -n 1 -w 250 127.0.0.1 >nul
goto :wait_loop

:server_ready
echo Servidor local pronto na porta %SERVER_PORT%.
goto :launch_game

:server_warn
echo AVISO: Nao foi possivel confirmar /health na porta %SERVER_PORT%.

:launch_game
set "GAME_EXE=%ROOT%\build\MLB16Recomp.exe"
if exist "%ROOT%\MLB16Recomp.exe" set "GAME_EXE=%ROOT%\MLB16Recomp.exe"
if not exist "%GAME_EXE%" goto :missing_exe

echo Iniciando jogo...
"%GAME_EXE%" --online --server-port=%SERVER_PORT% %*
if errorlevel 1 pause
exit /b %ERRORLEVEL%

:missing_exe
echo ERRO: Executavel nao encontrado: "%GAME_EXE%"
pause
exit /b 1
