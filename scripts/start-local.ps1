# One-command local startup (SQLite + Redis + backend + frontend), no Docker required.
# Usage: powershell -ExecutionPolicy Bypass -File scripts/start-local.ps1
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

function Test-Port($Port) {
  return (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Measure-Object).Count -gt 0
}

# 1. Redis (E:\Redis, default 127.0.0.1:6379)
if (-not (Test-Port 6379)) {
  if (Test-Path "E:\Redis\redis-server.exe") {
    Start-Process -FilePath "E:\Redis\redis-server.exe" -ArgumentList "redis.conf" -WorkingDirectory "E:\Redis" -WindowStyle Minimized
    Write-Host "[Redis] started from E:\Redis" -ForegroundColor Green
  } else {
    Write-Error "Redis not found at E:\Redis. Start it manually and retry."
  }
} else {
  Write-Host "[Redis] already running" -ForegroundColor Green
}

# 2. Backend on 8080 (8000 is occupied by Manager.exe on this machine)
# Use conda base Python 3.13 as the primary interpreter; fall back to project venv.
$CondaPython = "D:\conda\python.exe"
$VenvPython = "$Root\.venv\Scripts\python.exe"
if (-not (Test-Port 8080)) {
  if (Test-Path $CondaPython) {
    $PythonExe = $CondaPython
    Write-Host "[Backend] using conda base Python ($PythonExe)" -ForegroundColor Cyan
  } elseif (Test-Path $VenvPython) {
    $PythonExe = $VenvPython
    Write-Host "[Backend] conda not found; falling back to $VenvPython" -ForegroundColor Yellow
  } else {
    Write-Error "No Python interpreter found. Install conda or create .venv."
  }
  # F1：先跑迁移再起后端。旧库缺新列（如 conversations.kind）时 ORM 查询会 500，
  # 必须在uvicorn 启动前把 schema 对齐；Docker 入口 docker-start.sh 同样有这一步。
  Write-Host "[DB] applying migrations (alembic upgrade head)" -ForegroundColor Cyan
  Push-Location "$Root\server"
  try {
    & $PythonExe -m alembic upgrade head
    if ($LASTEXITCODE -ne 0) { throw "alembic upgrade head failed with exit code $LASTEXITCODE" }
    Write-Host "[DB] migrations up to date" -ForegroundColor Green
  } finally {
    Pop-Location
  }
  $Backend = Start-Process -FilePath $PythonExe `
    -ArgumentList "-m","uvicorn","app.main:app","--host","127.0.0.1","--port","8080" `
    -WorkingDirectory "$Root\server" -WindowStyle Minimized -PassThru
  Write-Host "[Backend] started on 8080 (PID $($Backend.Id))" -ForegroundColor Green
} else {
  Write-Host "[Backend] port 8080 already in use; assuming it is running" -ForegroundColor Yellow
}

# 3. Frontend on 5173
if (-not (Test-Port 5173)) {
  Start-Process -FilePath "cmd.exe" -ArgumentList "/c","npm.cmd run dev" `
    -WorkingDirectory "$Root\web" -WindowStyle Minimized
  Write-Host "[Frontend] starting on 5173" -ForegroundColor Green
} else {
  Write-Host "[Frontend] port 5173 already in use; open the URL shown in that window" -ForegroundColor Yellow
}

Write-Host ""
Write-Host "Open http://127.0.0.1:5173 in your browser." -ForegroundColor Cyan
Write-Host "If the frontend shows a different port (e.g. 5174), use that URL instead." -ForegroundColor Cyan
