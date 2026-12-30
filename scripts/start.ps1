# Start The Desk: dashboard + engine on http://127.0.0.1:8765
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
if (-not (Test-Path ".venv\Scripts\python.exe")) {
    Write-Host "Creating the virtual environment..."
    python -m venv .venv
    .\.venv\Scripts\python.exe -m pip install -r requirements.txt
}
if (-not (Test-Path ".env")) {
    Copy-Item ".env.example" ".env"
    Write-Host "Created .env (optional: add your SenseNova AI key there for the final call)." -ForegroundColor Yellow
}
$port = 8765
Start-Process "http://127.0.0.1:$port"
.\.venv\Scripts\python.exe -m dashboard.server
