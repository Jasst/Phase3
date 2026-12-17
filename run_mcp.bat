@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0"
set "PYTHONUTF8=1"

rem ---- Usage: run_mcp.bat [start|stop|status] [--no-deps] ----
rem start (default): start ONLY pulsenet-unified MCP server (web/chat app is not started or stopped).
rem        Like run_server.bat, starts Docker (SearXNG) and EasyDiffusion unless --no-deps is given.
rem stop: stop only the MCP process listening on PULSENET_UNIFIED_PORT (web app stays running).
rem status: show whether MCP is listening on PULSENET_UNIFIED_PORT.

set "MODE="
set "DEPS=1"
if "%~1"=="" set "MODE=start"
if /i "%~1"=="start" set "MODE=start"
if /i "%~1"=="stop" set "MODE=stop"
if /i "%~1"=="status" set "MODE=status"
if /i "%~1"=="--no-deps" (
    set "MODE=start"
    set "DEPS=0"
)
if /i "%~2"=="--no-deps" set "DEPS=0"
if not defined MODE (
    echo [error] Unknown argument: %~1
    echo Usage: run_mcp.bat [start ^| stop ^| status] [--no-deps]
    exit /b 1
)

rem ---- host/port from .env (default 127.0.0.1:8010), same as unified_mcp ----
set "MCP_HOST=127.0.0.1"
set "MCP_PORT=8010"
if exist ".env" (
    for /f "usebackq delims=" %%P in (`powershell -NoProfile -Command "$v='8010'; Get-Content '.env' -Encoding UTF8 | ForEach-Object { if ($_ -match '^\s*PULSENET_UNIFIED_PORT\s*=\s*(\d+)') { $v=$Matches[1] } }; $v"`) do set "MCP_PORT=%%P"
    for /f "usebackq delims=" %%H in (`powershell -NoProfile -Command "$v='127.0.0.1'; Get-Content '.env' -Encoding UTF8 | ForEach-Object { if ($_ -match '^\s*PULSENET_UNIFIED_HOST\s*=\s*(\S+)\s*$') { $v=$Matches[1] } }; $v"`) do set "MCP_HOST=%%H"
)

if /i "%MODE%"=="status" goto :status
if /i "%MODE%"=="stop" goto :stop
goto :start

:status
powershell -NoProfile -ExecutionPolicy Bypass -Command "$port=%MCP_PORT%; $found=$false; Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue | ForEach-Object { $found=$true; $p=Get-CimInstance Win32_Process -Filter ('ProcessId=' + $_.OwningProcess) -ErrorAction SilentlyContinue; $cmd=if($p){[string]$p.CommandLine}else{''}; if($cmd -match 'pulsenet\.unified_mcp'){ Write-Host ('[status] MCP is running: http://%MCP_HOST%:' + $port + '/mcp (PID ' + $_.OwningProcess + ')') } else { Write-Host ('[status] port ' + $port + ' is used by another process (PID ' + $_.OwningProcess + '): ' + $cmd) } }; if(-not $found){ Write-Host ('[status] MCP is not running: port ' + $port + ' is free') }"
exit /b 0

:stop
powershell -NoProfile -ExecutionPolicy Bypass -Command "$port=%MCP_PORT%; $conns=@(Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue); if($conns.Count -eq 0){ Write-Host ('[stop] MCP is not running: port ' + $port + ' is free'); exit 0 }; $hit=$false; foreach($c in $conns){ $p=Get-CimInstance Win32_Process -Filter ('ProcessId=' + $c.OwningProcess) -ErrorAction SilentlyContinue; $cmd=if($p){[string]$p.CommandLine}else{''}; if($p -and $cmd -match 'pulsenet\.unified_mcp'){ try { Stop-Process -Id $p.ProcessId -Force -ErrorAction Stop; Write-Host ('[stop] PID ' + $p.ProcessId + ' python - MCP stopped'); $hit=$true } catch { Write-Host ('[stop] failed to stop PID ' + $p.ProcessId + ': ' + $_.Exception.Message) } } else { Write-Host ('[stop] port ' + $port + ' is used by another process (PID ' + $c.OwningProcess + ') - skipped') } }; if($hit){ exit 0 } else { exit 1 }"
exit /b %ERRORLEVEL%

:start
if not exist ".venv\Scripts\activate.bat" (
    echo [setup] .venv not found. Create it: python -m venv .venv, then .venv\Scripts\pip install -r requirements.txt
    exit /b 1
)

rem ---- if the port is already busy, do not start a second MCP on the same port ----
powershell -NoProfile -Command "if (Get-NetTCPConnection -State Listen -LocalPort %MCP_PORT% -ErrorAction SilentlyContinue) { exit 0 } else { exit 1 }"
if not errorlevel 1 (
    echo [mcp] Port %MCP_PORT% is already busy - not starting.
    call :status
    exit /b 1
)

if "%DEPS%"=="0" (
    echo [mcp] Skipping helper services ^(--no-deps^).
    goto :run_mcp
)
call :start_docker
call :start_image
goto :run_mcp

:start_docker
rem ---- SearXNG via docker compose (optional; MCP itself does not need nginx) ----
docker info >nul 2>&1
if errorlevel 1 (
    echo [docker] Docker is not running or not installed - nginx/searxng skipped.
    exit /b 0
)

if not exist "searxng\.env" (
    echo [searxng] Creating searxng\.env with a random secret...
    python -c "import secrets; print('SEARXNG_SECRET=' + secrets.token_hex(32))" > "searxng\.env"
    if errorlevel 1 (
        echo [searxng] Failed to create searxng\.env - check that Python is available.
        del "searxng\.env" >nul 2>&1
    )
)

echo [docker] Starting SearXNG...
docker compose up -d searxng
if errorlevel 1 (
    echo [docker] SearXNG failed to start - web_search will use DuckDuckGo fallback.
) else (
    echo [docker] SearXNG started: http://127.0.0.1:8080
)
exit /b 0

:start_image
rem ---- local EasyDiffusion for MCP tool image_generate ----
echo [image] Starting EasyDiffusion (autostart from .env)...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start_easydiffusion.ps1"
if errorlevel 1 (
    echo [image] Warning: EasyDiffusion not started. image_generate will use the fallback backend.
)
exit /b 0

:run_mcp
call ".venv\Scripts\activate.bat"
echo [mcp] Starting pulsenet-unified MCP server on http://%MCP_HOST%:%MCP_PORT%/mcp ...
echo [mcp] Web/chat app is NOT started or stopped by this script.
echo [mcp] Owner token: PULSENET_MCP_TOKEN from .env; other keys: data_unified\tokens.sqlite.
echo [mcp] Ctrl+C - stop MCP. Stop: run_mcp.bat stop; status: run_mcp.bat status.
python -m pulsenet.unified_mcp serve
set "RC=%ERRORLEVEL%"
echo [mcp] MCP server stopped (exit code %RC%).
exit /b %RC%
