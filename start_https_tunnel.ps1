# Chanakya Research Commons — One-Command Local Server + Cloudflare HTTPS Tunnel
# Usage: .\start_https_tunnel.ps1

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ProjectRoot

$PythonExe = Join-Path $ProjectRoot ".venv-dmw\Scripts\python.exe"
$CloudflaredExe = Join-Path $ProjectRoot ".venv-dmw\Scripts\cloudflared.exe"

Write-Host "1/3 Checking Docker containers (PostgreSQL + pgvector & MinIO)..." -ForegroundColor Cyan
try {
    docker compose up -d
} catch {
    Write-Host "Docker Desktop is not running yet. Please open Docker Desktop first so PostgreSQL & MinIO can start, then re-run .\start_https_tunnel.ps1" -ForegroundColor Red
    exit 1
}

Write-Host "2/3 Starting Django server on http://127.0.0.1:8000 ..." -ForegroundColor Cyan
$DjangoProc = Start-Process -FilePath $PythonExe -ArgumentList "manage.py", "runserver", "127.0.0.1:8000", "--noreload" -PassThru -WindowStyle Minimized

Start-Sleep -Seconds 3

Write-Host "3/3 Opening free Cloudflare HTTPS Quick Tunnel..." -ForegroundColor Green
Write-Host "Look for the https://<name>.trycloudflare.com URL below! Press Ctrl+C to stop both tunnel & server." -ForegroundColor Yellow

try {
    & $CloudflaredExe tunnel --protocol http2 --url http://127.0.0.1:8000
} finally {
    if ($DjangoProc -and -not $DjangoProc.HasExited) {
        Stop-Process -Id $DjangoProc.Id -Force -ErrorAction SilentlyContinue
        Write-Host "Stopped local Django server." -ForegroundColor DarkGray
    }
}
