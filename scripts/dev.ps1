param([int]$Port = 8000)
Set-Location (Join-Path $PSScriptRoot '..')
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) { Write-Error 'uv не найден'; exit 1 }
uv sync
$env:PORT = $Port
if (-not $env:PUBLIC_URL) { $env:PUBLIC_URL = "http://localhost:$Port" }
Write-Host "Приложение: $env:PUBLIC_URL"
uv run uvicorn app.main:app --host 0.0.0.0 --port $Port --reload
