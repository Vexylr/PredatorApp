@echo off
setlocal EnableExtensions
cd /d "%~dp0"

if not exist "inbox" mkdir "inbox"

echo Predator local start
echo Folder: %CD%

python "%~dp0check-predator.py" --probe-health
if not errorlevel 1 (
  echo Server: already healthy on 8755
  goto check_app
)

python "%~dp0check-predator.py" --probe-port
if not errorlevel 1 (
  echo Server: port 8755 is in use but /health is not OK
  echo Leaving the existing process alone
  goto check_app
)

echo Server: not healthy, starting local server
start "Predator Server" /D "%~dp0" "%~dp0start-server.bat"
set /a tries=0

:wait_server
set /a tries+=1
python "%~dp0check-predator.py" --probe-health
if not errorlevel 1 (
  echo Server: healthy
  goto check_app
)
if %tries% GEQ 20 (
  echo Server: did not become healthy
  goto check_app
)
ping -n 2 127.0.0.1 >nul
goto wait_server

:check_app
python "%~dp0check-predator.py" --probe-app
if not errorlevel 1 (
  echo App: already running
  goto status
)

echo App: not running, starting Predator
start "Predator App" /D "%~dp0" "%~dp0start-app.bat"
ping -n 3 127.0.0.1 >nul

:status
echo.
python "%~dp0check-predator.py"
exit /b %ERRORLEVEL%
