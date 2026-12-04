@echo off
title Ontrology UI :7860
cd /d "E:\WorkingDir\Ontrology-Fabric\ui"
echo === Ontrology UI :7860 ===
echo Logging to E:\WorkingDir\Ontrology-Fabric\data\run_logs\ui.log
"E:\WorkingDir\Ontrology-Fabric\.venv\Scripts\python.exe" -m nl2sql_ui 1>>"E:\WorkingDir\Ontrology-Fabric\data\run_logs\ui.log" 2>>&1
echo.
echo Process exited with code %ERRORLEVEL%. Press any key to close.
pause >nul
