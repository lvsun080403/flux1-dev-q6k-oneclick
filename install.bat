@echo off
setlocal
cd /d "%~dp0"
echo ============================================================
echo   One-click deployment (English entry)
echo ============================================================
echo.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
set RC=%ERRORLEVEL%
echo.
if "%RC%"=="0" (echo [DONE] install finished) else (echo [FAILED] exit code %RC%, see run\install.log)
pause
exit /b %RC%