# Start the dummy Gold Layer API for the web UI. No repo venv, database, or API key.
#   .\run.ps1
#   .\run.ps1 -Port 8090
param([int]$Port = 8090)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not (Test-Path .\.venv\Scripts\python.exe)) {
    Write-Host "Creating .venv …"
    python -m venv .venv
}
& .\.venv\Scripts\python.exe -c "import fastapi, uvicorn" 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Host "Installing dummy API dependencies …"
    & .\.venv\Scripts\python.exe -m pip install --upgrade pip
    & .\.venv\Scripts\python.exe -m pip install -r requirements.txt
}

Write-Host ""
Write-Host "Dummy API  http://127.0.0.1:$Port"
Write-Host "Scenarios  http://127.0.0.1:$Port/dummy/scenarios"
Write-Host "Docs       http://127.0.0.1:$Port/docs"
Write-Host 'Point the web app at that base URL. Token: POST /auth/dev-token {"user_id":"ui-dev"}'
Write-Host ""
& .\.venv\Scripts\python.exe -m uvicorn app:app --host 127.0.0.1 --port $Port --reload
