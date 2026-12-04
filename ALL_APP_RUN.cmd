@echo off
REM Bypass Process-scoped execution policy for this run only (does not change machine policy).
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0ALL_APP_RUN.ps1" %*
exit /b %ERRORLEVEL%
