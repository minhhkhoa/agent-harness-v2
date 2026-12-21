#//- run.ps1 - script khởi chạy knowledge-server
$KNOWLEDGE_DIR = $PSScriptRoot
$ROOT = Resolve-Path "$KNOWLEDGE_DIR\..\.." | Select-Object -ExpandProperty Path

#//- trích xuất cổng cấu hình từ file .env nội bộ hoặc file .env gốc
$PORT = 4008
$localEnv = "$KNOWLEDGE_DIR\.env"
$rootEnv = "$ROOT\.env"

if (Test-Path $rootEnv) {
    Get-Content $rootEnv | ForEach-Object {
        $line = $_.Trim()
        if ($line -match "^KNOWLEDGE_PORT\s*=\s*(\d+)") {
            $PORT = [int]$matches[1]
        }
    }
}

if (Test-Path $localEnv) {
    Get-Content $localEnv | ForEach-Object {
        $line = $_.Trim()
        if ($line -match "^PORT\s*=\s*(\d+)") {
            $PORT = [int]$matches[1]
        }
    }
}

#//- thiết lập môi trường python và đường dẫn module
$env:PYTHONUNBUFFERED = "1"
$env:FORCE_COLOR = "1"
$env:PYTHONPATH = "$ROOT;$KNOWLEDGE_DIR"

$VENV_PY = "$ROOT\.venv\Scripts\python.exe"
$PythonExe = if (Test-Path $VENV_PY) { $VENV_PY } else { "python" }

Write-Host "==========================================================" -ForegroundColor Cyan
Write-Host "  KHOI CHAY KNOWLEDGE SERVER MICROSERVICE" -ForegroundColor Green
Write-Host "  Thu muc goc : $ROOT" -ForegroundColor Gray
Write-Host "  Cong API    : :$PORT" -ForegroundColor Yellow
Write-Host "  Docs API    : http://localhost:$PORT/docs" -ForegroundColor Yellow
Write-Host "==========================================================" -ForegroundColor Cyan

#//- thực thi uvicorn trực tiếp với hot reload
& $PythonExe -m uvicorn main:app --app-dir $KNOWLEDGE_DIR --host 0.0.0.0 --port $PORT --reload
