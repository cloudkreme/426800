@echo off
setlocal
cd /d "%~dp0"
title 426800

if not exist ".venv\Scripts\python.exe" (
  echo 426800 is not installed yet.
  echo Please double-click install.bat first.
  echo.
  pause
  exit /b 1
)

call ".venv\Scripts\activate.bat"
set "OPENFLAG=--open"
:run
echo Starting 426800...
echo (Keep this window open while you play. Close it to stop the program.)
echo.
python -u bridge.py %OPENFLAG%
if %errorlevel%==75 (
  echo.
  echo 426800 was updated. Restarting...
  set "OPENFLAG="
  goto run
)

echo.
echo 426800 stopped. If this was unexpected, scroll up for the error message.
pause
