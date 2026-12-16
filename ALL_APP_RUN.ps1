#Requires -Version 5.1
<#
.SYNOPSIS
  Ensure the shared .venv exists (create + install if needed), then start MCP + API + UI + React web.

.DESCRIPTION
  1. Use repo .venv if present; otherwise create it with Python 3.12+ and
     `pip install -r requirements.lock`.
  2. Activate that env in each app window.
  3. Run alembic (unless -NoMigrate), then MCP :8001, API :8000, UI :7860.
  4. React web app (web/) on :5173: needs Node.js 18+; runs npm ci the first time (skip with -NoWeb).

.EXAMPLE
  .\ALL_APP_RUN.cmd
  .\ALL_APP_RUN.cmd -Stop
  .\ALL_APP_RUN.cmd -Reinstall
  .\ALL_APP_RUN.cmd -NoWeb
#>
[CmdletBinding()]
param(
    [switch]$NoMigrate,
    [switch]$Stop,
    [switch]$Reinstall,
    [switch]$SkipInstall,
    [switch]$NoWeb,
    [string]$Python = ""
)

$ErrorActionPreference = "Stop"
$Root = $PSScriptRoot
if (-not $Root) { $Root = Split-Path -Parent $MyInvocation.MyCommand.Path }

$VenvDir = Join-Path $Root ".venv"
$VenvPy = Join-Path $VenvDir "Scripts\python.exe"
$LockFile = Join-Path $Root "requirements.lock"
$Marker = Join-Path $VenvDir ".ontrology_deps_ok"

function Test-PortOpen([int]$Port) {
    try {
        $c = New-Object System.Net.Sockets.TcpClient
        $c.Connect("127.0.0.1", $Port)
        $c.Close()
        return $true
    } catch { return $false }
}

function Wait-Port([int]$Port, [int]$TimeoutSec = 90) {
    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    while ((Get-Date) -lt $deadline) {
        if (Test-PortOpen $Port) { return }
        Start-Sleep -Milliseconds 500
    }
    throw "Timed out waiting for port $Port"
}

function Stop-AppPorts {
    foreach ($port in 8001, 8000, 7860, 5173) {
        $conns = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
        foreach ($c in $conns) {
            if ($c.OwningProcess) {
                Write-Host "Stopping PID $($c.OwningProcess) on port $port"
                Stop-Process -Id $c.OwningProcess -Force -ErrorAction SilentlyContinue
            }
        }
    }
}

function Get-BootstrapPython {
    param([string]$Override)
    if ($Override) {
        if (-not (Test-Path $Override)) { throw "Python not found: $Override" }
        return (Resolve-Path $Override).Path
    }
    # Prefer the Windows py launcher for 3.12, then python3/python on PATH
    $pyLauncher = Get-Command py -ErrorAction SilentlyContinue
    if ($pyLauncher) {
        try {
            $out = & py -3.12 -c "import sys; print(sys.executable)" 2>$null
            if ($LASTEXITCODE -eq 0 -and $out) { return $out.Trim() }
        } catch { }
        try {
            $out = & py -3 -c "import sys; print(sys.executable)" 2>$null
            if ($LASTEXITCODE -eq 0 -and $out) { return $out.Trim() }
        } catch { }
    }
    foreach ($name in @("python3.12", "python3", "python")) {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue
        if ($cmd) { return $cmd.Source }
    }
    throw "No system Python found. Install Python 3.12+ (winget install Python.Python.3.12) then re-run."
}

function Invoke-Native {
    # Run an exe and print its output without polluting the function return pipeline.
    param([Parameter(Mandatory)][string]$FilePath, [Parameter(ValueFromRemainingArguments = $true)][string[]]$ArgumentList)
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $FilePath @ArgumentList 2>&1 | ForEach-Object { Write-Host $_ }
        return [int]$LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prev
    }
}

function Test-VenvHealthy {
    param([string]$PythonExe)
    if (-not (Test-Path $PythonExe)) { return $false }
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $null = & $PythonExe -c "import fastapi, gradio, fastmcp, alembic" 2>&1
        return ($LASTEXITCODE -eq 0)
    } finally {
        $ErrorActionPreference = $prev
    }
}

function Ensure-Venv {
    param([string]$BootstrapPython, [switch]$ForceReinstall, [switch]$Skip)

    $created = $false
    if (-not (Test-Path $VenvPy)) {
        Write-Host "Creating shared virtualenv at $VenvDir …" -ForegroundColor Cyan
        $code = Invoke-Native $BootstrapPython -m venv $VenvDir
        if ($code -ne 0 -or -not (Test-Path $VenvPy)) {
            throw "Failed to create .venv with $BootstrapPython"
        }
        $created = $true
    } else {
        Write-Host "Using existing virtualenv: $VenvDir" -ForegroundColor Cyan
    }

    if ($Skip) {
        Write-Host "Skipping dependency install (-SkipInstall)."
        return , $VenvPy
    }

    $healthy = Test-VenvHealthy $VenvPy
    $needInstall = $ForceReinstall -or $created -or -not (Test-Path $Marker) -or -not $healthy
    if (-not $needInstall) {
        Write-Host "Dependencies look OK (fastapi/gradio/fastmcp/alembic importable)."
        return , $VenvPy
    }

    if (-not (Test-Path $LockFile)) {
        throw "Missing requirements.lock at repo root — cannot install dependencies."
    }

    Write-Host "Installing dependencies from requirements.lock (this can take a few minutes)…" -ForegroundColor Cyan
    $pipLog = Join-Path $Root "data\run_logs\pip_install.log"
    New-Item -ItemType Directory -Force -Path (Split-Path $pipLog) | Out-Null

    $code = Invoke-Native $VenvPy -m pip install --upgrade pip
    if ($code -ne 0) { throw "pip upgrade failed (exit $code)" }

    # Quiet-ish install: still log full output to file; show a short progress line
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $VenvPy -m pip install -r $LockFile *> $pipLog
        $code = [int]$LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prev
    }
    if ($code -ne 0) {
        Get-Content $pipLog -Tail 40 | ForEach-Object { Write-Host $_ }
        throw "pip install -r requirements.lock failed (exit $code). Full log: $pipLog"
    }
    Write-Host "pip install finished (log: $pipLog)"

    if (-not (Test-VenvHealthy $VenvPy)) {
        throw "Install finished but required packages still do not import. See $pipLog"
    }
    Set-Content -Path $Marker -Value (Get-Date -Format o) -Encoding ascii
    Write-Host "Virtualenv ready." -ForegroundColor Green
    return , $VenvPy
}

function Ensure-DotEnvs {
    foreach ($proj in @("mcp_server", "api", "ui")) {
        $envPath = Join-Path $Root "$proj\.env"
        $example = Join-Path $Root "$proj\.env.example"
        if (-not (Test-Path $envPath)) {
            if (Test-Path $example) {
                Copy-Item $example $envPath
                Write-Host "Created $proj\.env from .env.example — fill in secrets before use." -ForegroundColor Yellow
            } else {
                throw "Missing $proj\.env and no .env.example to copy."
            }
        }
    }
}

if ($Stop) {
    Stop-AppPorts
    Write-Host "Stopped listeners on 8001 / 8000 / 7860 / 5173 (if any)."
    exit 0
}

Write-Host "Root: $Root"
$bootstrap = if ($Python) { Get-BootstrapPython -Override $Python } else { Get-BootstrapPython }
Write-Host "Bootstrap Python: $bootstrap"

$Py = Ensure-Venv -BootstrapPython $bootstrap -ForceReinstall:$Reinstall -Skip:$SkipInstall
# Ensure-Venv may return a single-element array; normalize to one path string
if ($Py -is [Array]) { $Py = [string]$Py[-1] }
$Py = [string]$Py
if (-not (Test-Path -LiteralPath $Py)) {
    throw "Resolved Python path is invalid: '$Py'"
}
Write-Host "App Python: $Py"
Ensure-DotEnvs

if (-not $NoMigrate) {
    Write-Host "Migrating API context store (alembic upgrade head)…"
    Push-Location (Join-Path $Root "api")
    try {
        $code = Invoke-Native $Py -m alembic upgrade head
        if ($code -ne 0) { throw "alembic failed with exit $code" }
    } finally {
        Pop-Location
    }
}

$logDir = Join-Path $Root "data\run_logs"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null

function Get-Npm {
    # npm.cmd from PATH, else the default Node.js install folder.
    $cmd = Get-Command npm.cmd -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $default = Join-Path (Join-Path $env:ProgramFiles "nodejs") "npm.cmd"
    if (Test-Path $default) { return $default }
    return $null
}

function Start-WebWindow {
    param([string]$Npm, [string]$WebDir, [string]$LogFile)
    $nodeDir = Split-Path -Parent $Npm
    $bat = @"
@echo off
title Ontrology Web :5173
cd /d "$WebDir"
set "PATH=$nodeDir;%PATH%"
echo === Ontrology Web :5173 ===
echo Logging to $LogFile
call "$Npm" run dev -- --host 127.0.0.1 --port 5173 --strictPort 1>>"$LogFile" 2>>&1
echo.
echo Process exited with code %ERRORLEVEL%. Press any key to close.
pause >nul
"@
    $batPath = Join-Path $logDir "start_Ontrology_Web_5173.cmd"
    Set-Content -Path $batPath -Value $bat -Encoding ASCII
    Start-Process -FilePath "cmd.exe" -ArgumentList "/k", "`"$batPath`"" -WorkingDirectory $WebDir
}

function Start-AppWindow {
    # Launch via cmd.exe so Python/uvicorn stderr is not wrapped as PowerShell ErrorRecords.
    param(
        [string]$Title,
        [string]$WorkDir,
        [string]$ModuleArgs,  # e.g. '-m nl2sql_api.rest --host 127.0.0.1 --port 8000'
        [string]$LogFile
    )
    $bat = @"
@echo off
title $Title
cd /d "$WorkDir"
echo === $Title ===
echo Logging to $LogFile
"$Py" $ModuleArgs 1>>"$LogFile" 2>>&1
echo.
echo Process exited with code %ERRORLEVEL%. Press any key to close.
pause >nul
"@
    $batPath = Join-Path $logDir ("start_" + ($Title -replace "[^A-Za-z0-9]+", "_") + ".cmd")
    Set-Content -Path $batPath -Value $bat -Encoding ASCII
    Start-Process -FilePath "cmd.exe" -ArgumentList "/k", "`"$batPath`"" -WorkingDirectory $WorkDir
}

Write-Host "Starting MCP on :8001…"
Start-AppWindow -Title "Ontrology MCP :8001" -WorkDir (Join-Path $Root "mcp_server") `
    -ModuleArgs "-m fabric_mcp.server" -LogFile (Join-Path $logDir "mcp.log")
Wait-Port 8001 90
Write-Host "MCP is up."

Write-Host "Starting API on :8000…"
Start-AppWindow -Title "Ontrology API :8000" -WorkDir (Join-Path $Root "api") `
    -ModuleArgs "-m nl2sql_api.rest --host 127.0.0.1 --port 8000" -LogFile (Join-Path $logDir "api.log")
Wait-Port 8000 90
Write-Host "API is up."

Write-Host "Starting UI on :7860…"
Start-AppWindow -Title "Ontrology UI :7860" -WorkDir (Join-Path $Root "ui") `
    -ModuleArgs "-m nl2sql_ui" -LogFile (Join-Path $logDir "ui.log")
Wait-Port 7860 90

$webUp = $false
if (-not $NoWeb) {
    $npm = Get-Npm
    $webDir = Join-Path $Root "web"
    if (-not $npm) {
        Write-Host "Node.js not found: skipping the React web app (install Node 18+, or pass -NoWeb)." -ForegroundColor Yellow
    } elseif (Test-PortOpen 5173) {
        Write-Host "Port 5173 is already in use: leaving the running web app as it is." -ForegroundColor Yellow
        $webUp = $true
    } else {
        if (-not (Test-Path (Join-Path $webDir "node_modules"))) {
            Write-Host "Installing web dependencies (npm ci)…" -ForegroundColor Cyan
            Push-Location $webDir
            try {
                $env:PATH = (Split-Path -Parent $npm) + ";" + $env:PATH
                $code = Invoke-Native $npm ci
                if ($code -ne 0) { throw "npm ci failed with exit $code" }
            } finally {
                Pop-Location
            }
        }
        Write-Host "Starting React web app on :5173…"
        Start-WebWindow -Npm $npm -WebDir $webDir -LogFile (Join-Path $logDir "web.log")
        Wait-Port 5173 90
        $webUp = $true
    }
}

Write-Host ""
Write-Host "All apps running (venv: $VenvDir):" -ForegroundColor Green
Write-Host "  MCP  http://127.0.0.1:8001/mcp"
Write-Host "  API  http://127.0.0.1:8000/docs   (health: /health)"
Write-Host "  UI   http://127.0.0.1:7860"
if ($webUp) { Write-Host "  Web  http://127.0.0.1:5173   (React)" }
Write-Host "Logs:  $logDir"
Write-Host "Stop:  .\ALL_APP_RUN.cmd -Stop   (or close the app windows)"
