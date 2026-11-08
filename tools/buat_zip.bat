@echo off
cd /d "%~dp0.."
if exist 426800-Bridge.zip del 426800-Bridge.zip
if exist _zip rmdir /s /q _zip
robocopy bridge _zip\426800-Bridge /E /XD .venv __pycache__ models ocr_log /XF config.json last_ocr.png last_ban.png *.bak *.new >nul
powershell -NoProfile -Command "Compress-Archive -Path '_zip\426800-Bridge' -DestinationPath '426800-Bridge.zip' -Force"
rmdir /s /q _zip
echo Selesai: 426800-Bridge.zip (di folder utama repo) siap diunggah lewat situs.
pause
