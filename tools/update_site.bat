@echo off
cd /d "%~dp0.."
copy /Y "wordhelper\index.html" "site\index.html" >nul
if errorlevel 1 (
  echo Gagal menyalin. Pastikan folder wordhelper ada di folder utama repo.
  pause
  exit /b 1
)
robocopy "wordhelper\css" "site\css" /E /PURGE >nul
robocopy "wordhelper\js" "site\js" /E /PURGE >nul
if errorlevel 8 (
  echo Gagal menyalin folder css atau js dari wordhelper.
  pause
  exit /b 1
)
echo index.html, css\, dan js\ dari folder wordhelper sudah disalin ke folder site.
echo Sekarang buka GitHub Desktop: tulis ringkasan perubahan, klik Commit to main, lalu Push origin.
echo Vercel memperbarui situs otomatis.
pause
