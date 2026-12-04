@echo off
title Ontrology MCP :8001
cd /d "E:\WorkingDir\Ontrology-Fabric\mcp_server"
echo === Ontrology MCP :8001 ===
echo Logging to E:\WorkingDir\Ontrology-Fabric\data\run_logs\mcp.log
"E:\WorkingDir\Ontrology-Fabric\.venv\Scripts\python.exe" -m fabric_mcp.server 1>>"E:\WorkingDir\Ontrology-Fabric\data\run_logs\mcp.log" 2>>&1
echo.
echo Process exited with code %ERRORLEVEL%. Press any key to close.
pause >nul
