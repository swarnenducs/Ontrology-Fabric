@echo off
title Ontrology API :8000
cd /d "E:\WorkingDir\Ontrology-Fabric\api"
echo === Ontrology API :8000 ===
echo Logging to E:\WorkingDir\Ontrology-Fabric\data\run_logs\api.log
"E:\WorkingDir\Ontrology-Fabric\.venv\Scripts\python.exe" -m nl2sql_api.rest --host 127.0.0.1 --port 8000 1>>"E:\WorkingDir\Ontrology-Fabric\data\run_logs\api.log" 2>>&1
echo.
echo Process exited with code %ERRORLEVEL%. Press any key to close.
pause >nul
