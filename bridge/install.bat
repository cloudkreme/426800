@echo off
setlocal
cd /d "%~dp0"
title 426800 - Install

echo ============================================================
echo   426800 - one-time installer
echo ============================================================
echo.

rem ---- 1. find a suitable Python (3.10 - 3.14), newest-friendly order ----
set "PY="
for %%V in (3.12 3.11 3.13 3.10 3.14) do (
  if not defined PY (
    py -%%V -c "import sys" >nul 2>&1 && set "PY=py -%%V"
  )
)
if not defined PY (
  python -c "import sys; sys.exit(0 if (3,10) <= sys.version_info[:2] <= (3,14) else 1)" >nul 2>&1 && set "PY=python"
)
if not defined PY (
  echo [ERROR] Python 3.10 - 3.14 was not found.
  echo.
  echo   1. Download Python 3.12 from https://www.python.org/downloads/
  echo   2. In the installer, tick "Add python.exe to PATH" and keep "tcl/tk" ticked.
  echo   3. Run this install.bat again.
  echo.
  pause
  exit /b 1
)
echo Using Python: %PY%
%PY% --version
echo.

rem ---- 2. virtual environment (keeps everything inside this folder) ----
if exist ".venv\Scripts\python.exe" (
  echo Virtual environment already exists, reusing it.
) else (
  echo Creating virtual environment...
  %PY% -m venv .venv
  if errorlevel 1 goto :fail
)
call ".venv\Scripts\activate.bat"
python -m pip install --upgrade pip
if errorlevel 1 echo [WARNING] Could not upgrade pip, continuing with the current version.

rem ---- 3. libraries (PyTorch CPU build first: much smaller than the default one) ----
echo.
echo Installing PyTorch (CPU). This is the big download, please wait...
python -m pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu
if errorlevel 1 goto :fail

echo.
echo Installing the other libraries...
python -m pip install -r requirements.txt
if errorlevel 1 goto :fail

rem ---- 4. sanity checks ----
echo.
python -c "import tkinter" >nul 2>&1
if errorlevel 1 (
  echo [WARNING] Python's tkinter is missing. "Pick OCR area" will not work.
  echo           Re-install Python from python.org and keep "tcl/tk and IDLE" ticked.
)
python -c "import easyocr, cv2, mss, keyboard, websockets, numpy; print('All libraries OK')"
if errorlevel 1 goto :fail

echo.
echo ============================================================
echo   Done! Now double-click  start.bat  to run the program.
echo   (First start takes ~20 seconds while the OCR model loads.)
echo ============================================================
echo.
pause
exit /b 0

:fail
echo.
echo [ERROR] Installation failed. Scroll up to read the error message.
echo         Common fixes: check your internet connection, then run install.bat again.
echo.
pause
exit /b 1
