@echo off
setlocal EnableExtensions
cd /d "%~dp0"

python "%~dp0check-predator.py" --probe-app
if not errorlevel 1 (
  echo Predator already running
  exit /b 0
)

if not exist "%~dp0Predator.exe" (
  echo Predator.exe is missing. Run build-app.bat first.
  exit /b 1
)

echo Starting Predator
start "Predator" /D "%~dp0" "%~dp0Predator.exe"
exit /b 0
