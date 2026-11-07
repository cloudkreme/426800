@echo off
cd /d "%~dp0"
copy /Y "..\wordhelper\index.html" "site\index.html" >nul
if errorlevel 1 (
  echo Gagal menyalin. Pastikan folder wordhelper ada di samping folder ini.
  pause
  exit /b 1
)
echo index.html dari folder wordhelper sudah disalin ke folder site.
echo Sekarang buka GitHub Desktop: tulis ringkasan perubahan, klik Commit to main, lalu Push origin.
echo Vercel memperbarui situs otomatis.
pause
