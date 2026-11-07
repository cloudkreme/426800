@echo off
cd /d "%~dp0"
if exist 426800-Bridge.zip del 426800-Bridge.zip
powershell -NoProfile -Command "Compress-Archive -Path 'Bridge\426800-Bridge' -DestinationPath '426800-Bridge.zip' -Force"
echo Selesai: 426800-Bridge.zip siap dikirim ke teman.
pause
