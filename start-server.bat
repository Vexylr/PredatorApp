@echo off
setlocal EnableExtensions
cd /d "%~dp0"

python "%~dp0check-predator.py" --probe-health
if not errorlevel 1 (
  echo Predator server already healthy at http://127.0.0.1:8755
  exit /b 0
)

python "%~dp0check-predator.py" --probe-port
if not errorlevel 1 (
  echo Port 8755 is in use but /health is not OK
  echo Leaving the existing process alone
  exit /b 1
)

echo Starting Predator server on http://127.0.0.1:8755
python server.py
exit /b %ERRORLEVEL%
