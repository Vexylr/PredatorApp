@echo off
setlocal EnableExtensions
cd /d "%~dp0"

python -m PyInstaller --noconfirm --clean --onefile --windowed --name Predator --icon "%~dp0predator.ico" --distpath "%~dp0" --workpath "%~dp0build" --specpath "%~dp0build" "%~dp0app.py"
if errorlevel 1 (
  echo Predator build failed
  exit /b 1
)

echo Built %~dp0Predator.exe
exit /b 0
