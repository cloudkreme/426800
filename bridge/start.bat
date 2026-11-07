@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
title 426800 - Bridge
mode con: cols=110 lines=36 >nul 2>&1

if not exist ".venv\Scripts\python.exe" (
  echo.
  echo  [!] 426800 belum dipasang. Klik dua kali install.bat dulu.
  echo.
  pause
  exit /b 1
)

call ".venv\Scripts\activate.bat"
set "OPENFLAG=--open"
:run
cls
python -u bridge.py %OPENFLAG%
if %errorlevel%==75 (
  echo.
  echo  [+] 426800 diperbarui. Memulai ulang...
  set "OPENFLAG="
  timeout /t 2 /nobreak >nul
  goto run
)

echo.
echo  [-] 426800 berhenti. Jika ini tidak disengaja, gulir ke atas untuk melihat pesan error.
echo.
pause
