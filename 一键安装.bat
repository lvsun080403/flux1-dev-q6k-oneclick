@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
echo ============================================================
echo   一键部署：FLUX.1-dev Q6_K
echo ============================================================
echo.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
set RC=%ERRORLEVEL%
echo.
if "%RC%"=="0" (echo [完成] 安装成功) else (echo [失败] 退出码 %RC%，看 run\install.log)
pause
exit /b %RC%