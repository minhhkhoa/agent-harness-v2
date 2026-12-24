#//- xh.ps1 - script quản lý các service dev của agent-harness-v2 trên windows
#//- sử dụng: .\xh <lệnh> [service] hoặc .\xh.bat <lệnh> [service]
#//- các lệnh: start | stop | restart | status | logs | test
#//- các service: redis | agent | mock | all

$ROOT = $PSScriptRoot
if (-not $ROOT) {
    $ROOT = (Get-Location).Path
}

$RUN = Join-Path $ROOT ".devrun"
if (-not (Test-Path $RUN)) {
    New-Item -ItemType Directory -Path $RUN -Force | Out-Null
}

$AGENT_DIR = Join-Path $ROOT "apps\agent-server"
$AGENT_PORT = 8000
$MOCK_PORT = 9001
$REDIS_PORT = 6379
$REDIS_CONTAINER = "agent-harness-v2-redis"

#//- trích xuất cổng cấu hình từ apps/agent-server/.env nếu có
$envFile = Join-Path $AGENT_DIR ".env"
if (Test-Path $envFile) {
    Get-Content $envFile | ForEach-Object {
        $line = $_.Trim()
        if ($line -match "^PORT\s*=\s*(\d+)") {
            $AGENT_PORT = [int]$matches[1]
        }
        if ($line -match "^REDIS_URL\s*=\s*.*?:(\d+)") {
            $REDIS_PORT = [int]$matches[1]
        }
    }
}

$VENV_PY_ROOT = Join-Path $ROOT ".venv\Scripts\python.exe"
$VENV_PY_AGENT = Join-Path $AGENT_DIR ".venv\Scripts\python.exe"
if (Test-Path $VENV_PY_AGENT) {
    $PythonExe = $VENV_PY_AGENT
} elseif (Test-Path $VENV_PY_ROOT) {
    $PythonExe = $VENV_PY_ROOT
} else {
    $PythonExe = "python"
}

$env:PYTHONUNBUFFERED = "1"

#//- bọc chuỗi tham số trong dấu nháy kép an toàn cho cmd
function Quote-CmdArg($value) {
    return '"' + ($value -replace '"', '\"') + '"'
}

#//- khởi chạy tiến trình chạy ngầm không hiện cửa sổ terminal
function Start-CmdBackground($name, $workingDirectory, $commandLine) {
    $logFile = Join-Path $RUN "$name.log"
    $pidFile = Join-Path $RUN "$name.pid"
    if (Test-Path $logFile) {
        Clear-Content $logFile -ErrorAction SilentlyContinue
    }
    $fullCommand = "call $commandLine >> $(Quote-CmdArg $logFile) 2>&1"
    $proc = Start-Process -FilePath "cmd.exe" -ArgumentList @("/d", "/c", $fullCommand) -WorkingDirectory $workingDirectory -WindowStyle Hidden -PassThru
    $proc.Id | Out-File -FilePath $pidFile -Encoding ascii -Force
    return $proc
}

#//- kiểm tra cổng có đang được lắng nghe hay không
function Port-Up($port) {
    return (Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue) -ne $null
}

#//- kiểm tra docker desktop đã được bật hay chưa
function Docker-Up {
    & docker info > $null 2>&1
    return ($LASTEXITCODE -eq 0)
}

#//- kiểm tra container docker có đang chạy hay không
function Container-Running($name) {
    $res = & docker inspect -f "{{.State.Running}}" $name 2>$null
    if ($LASTEXITCODE -ne 0 -or $null -eq $res) {
        return $false
    }
    $state = ($res | Select-Object -First 1).ToString().Trim().ToLowerInvariant()
    return ($state -eq "true")
}

#//- lấy danh sách process id đang chiếm dụng cổng
function Get-ProcessByPort($port) {
    $conn = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
    if ($conn) {
        return ($conn | Select-Object -ExpandProperty OwningProcess -Unique)
    }
    return $null
}

#//- tắt các tiến trình đang chiếm cổng bằng taskkill
function Kill-Port($port) {
    $pids = Get-ProcessByPort $port
    if ($pids) {
        foreach ($p in $pids) {
            if ($p -and $p -ne 0) {
                taskkill /F /T /PID $p > $null 2>&1
            }
        }
    }
}

#//- dừng service theo file pid và giải phóng cổng
function Stop-Pid($name, $port) {
    $f = Join-Path $RUN "$name.pid"
    $killed = 0
    if (Test-Path $f) {
        $pidStr = Get-Content $f -Raw
        if ($pidStr -match "\d+") {
            $processId = [int]$pidStr
            if (Get-Process -Id $processId -ErrorAction SilentlyContinue) {
                taskkill /F /T /PID $processId > $null 2>&1
                $killed = 1
            }
        }
        Remove-Item $f -Force
    }
    if ($null -ne $port -and (Port-Up $port)) {
        Kill-Port $port
        $killed = 1
    }
    if ($killed -eq 1) {
        Write-Host "  $($name)    : TAT"
    } else {
        Write-Host "  $($name)    : (khong chay)"
    }
}

# ========================================================
# 1. HA TANG DOCKER (Redis Cache)
# ========================================================

function Start-Redis {
    if (-not (Docker-Up)) {
        Write-Host "  redis    : Loi -- Docker daemon chua chay (mo Docker Desktop)"
        return
    }
    if (Port-Up $REDIS_PORT -or (Container-Running $REDIS_CONTAINER)) {
        Write-Host "  redis    : da chay (:$REDIS_PORT)"
        return
    }
    Push-Location $ROOT
    try {
        docker compose up -d redis > $null 2>&1
    } finally {
        Pop-Location
    }
    for ($i = 0; $i -lt 10; $i++) {
        Start-Sleep -Seconds 1
        if (Port-Up $REDIS_PORT -or (Container-Running $REDIS_CONTAINER)) {
            Write-Host "  redis    : BAT (:$REDIS_PORT Redis Cache)"
            return
        }
    }
    Write-Host "  redis    : dang khoi dong (:$REDIS_PORT) -- .\xh logs redis"
}

function Stop-Redis {
    if (-not (Docker-Up)) { return }
    Push-Location $ROOT
    try {
        docker compose stop redis > $null 2>&1
    } finally {
        Pop-Location
    }
    Write-Host "  redis    : TAT"
}

# ========================================================
# 2. DICH VU AGENT SERVER LOCAL (Hot-Reload)
# ========================================================

function Start-Agent {
    if (Port-Up $AGENT_PORT) {
        Write-Host "  agent    : da chay (:$AGENT_PORT)"
        return
    }
    if (-not (Test-Path $envFile)) {
        Write-Host "  agent    : Canh bao -- chua co apps\agent-server\.env (hay copy tu .env.example)"
    }
    $cmd = "$(Quote-CmdArg $PythonExe) -m uvicorn app.main:app --reload --host 0.0.0.0 --port $AGENT_PORT"
    Start-CmdBackground "agent" $AGENT_DIR $cmd | Out-Null

    for ($i = 0; $i -lt 15; $i++) {
        Start-Sleep -Seconds 1
        if (Port-Up $AGENT_PORT) {
            Write-Host "  agent    : BAT (:$AGENT_PORT Agent Server [Local])"
            return
        }
    }
    Write-Host "  agent    : dang khoi dong (:$AGENT_PORT) -- .\xh logs agent"
}

function Stop-Agent {
    Stop-Pid "agent" $AGENT_PORT
}

#//- khoi chay mock business tools server chay ngam o port 9001
function Start-Mock {
    if (Port-Up $MOCK_PORT) {
        Write-Host "  mock     : da chay (:$MOCK_PORT)"
        return
    }
    $cmd = "$(Quote-CmdArg $PythonExe) scripts/mock_tools_server.py"
    Start-CmdBackground "mock" $AGENT_DIR $cmd | Out-Null

    for ($i = 0; $i -lt 10; $i++) {
        Start-Sleep -Seconds 1
        if (Port-Up $MOCK_PORT) {
            Write-Host "  mock     : BAT (:$MOCK_PORT Mock Tools Server [Local])"
            return
        }
    }
    Write-Host "  mock     : dang khoi dong (:$MOCK_PORT) -- .\xh logs mock"
}

function Stop-Mock {
    Stop-Pid "mock" $MOCK_PORT
}

# ========================================================
# 3. TRANG THAI, LOGS VA TEST
# ========================================================

function Show-Status {
    Write-Host "Trang thai he thong AGENT HARNESS V2 (Windows Local):"
    if (Port-Up $REDIS_PORT -or (Container-Running $REDIS_CONTAINER)) {
        Write-Host "  [Docker] redis        : . BAT :$REDIS_PORT (Redis Cache)"
    } else {
        Write-Host "  [Docker] redis        : o tat (:$REDIS_PORT)"
    }
    if (Port-Up $AGENT_PORT) {
        Write-Host "  [Local]  agent-server : . BAT :$AGENT_PORT (API: http://localhost:$AGENT_PORT | Docs: http://localhost:$AGENT_PORT/docs)"
    } else {
        Write-Host "  [Local]  agent-server : o tat (:$AGENT_PORT)"
    }
    if (Port-Up $MOCK_PORT) {
        Write-Host "  [Local]  mock-tools   : . BAT :$MOCK_PORT (http://localhost:$MOCK_PORT/health)"
    } else {
        Write-Host "  [Local]  mock-tools   : o tat (:$MOCK_PORT)"
    }
}

function Show-Logs($service) {
    switch ($service) {
        { $_ -in "agent", "brain", "app" } {
            $f = Join-Path $RUN "agent.log"
            if (Test-Path $f) {
                Write-Host "-> Dang theo doi logs cua Agent Server (Ctrl+C de thoat)..."
                Get-Content $f -Wait -Tail 30
            } else {
                Write-Host "Chua co file log: $f"
            }
        }
        "redis" {
            if (Docker-Up) {
                Push-Location $ROOT
                try {
                    docker compose logs -f redis
                } finally {
                    Pop-Location
                }
            } else {
                Write-Host "Docker daemon chua chay."
            }
        }
        "mock" {
            $f = Join-Path $RUN "mock.log"
            if (Test-Path $f) {
                Write-Host "-> Dang theo doi logs cua Mock Tools Server (Ctrl+C de thoat)..."
                Get-Content $f -Wait -Tail 30
            } else {
                Write-Host "Chua co file log: $f"
            }
        }
        default {
            Write-Host "Service khong hop le: $service"
            Write-Host "Logs ho tro: redis | agent | mock"
        }
    }
}

function Run-Tests {
    Write-Host "-> Dang chay kiem thu tu dong (pytest)..."
    Push-Location $AGENT_DIR
    try {
        & $PythonExe -m pytest -v
        exit $LASTEXITCODE
    } finally {
        Pop-Location
    }
}

# ========================================================
# 4. DIEU PHOI LENH
# ========================================================

$CMD = $args[0]
$SVC = $args[1]

if ($null -eq $CMD) { $CMD = "status" }
if ($null -eq $SVC) { $SVC = "all" }

function Do-Each($action) {
    if ($SVC -in "all", "default") {
        if ($action -eq "Start") {
            Write-Host "-> 1. Khoi dong ha tang Redis Cache (Docker :$REDIS_PORT)..."
            Start-Redis
            Write-Host "-> 2. Khoi dong Mock Tools Server (Local :$MOCK_PORT)..."
            Start-Mock
            Write-Host "-> 3. Khoi dong Agent Server (Local :$AGENT_PORT)..."
            Start-Agent
            Write-Host ""
            Show-Status
            Write-Host ""
        } elseif ($action -eq "Stop") {
            Write-Host "[x] Tat cac dich vu..."
            Stop-Agent
            Stop-Mock
            Stop-Redis
            Write-Host "  Toan bo dich vu: DA TAT"
        }
    } else {
        switch ($SVC) {
            "redis" { & "$action-Redis" }
            "mock"  { & "$action-Mock" }
            { $_ -in "agent", "brain", "app" } { & "$action-Agent" }
            default {
                Write-Host "Service khong hop le: $SVC (redis|agent|mock|all)"
                exit 1
            }
        }
    }
}

switch ($CMD) {
    "start"   { Do-Each "Start" }
    "stop"    { Do-Each "Stop" }
    "restart" { Do-Each "Stop"; Start-Sleep -Seconds 1; Do-Each "Start" }
    "status"  { Show-Status }
    "logs"    { Show-Logs $args[1] }
    "test"    { Run-Tests }
    default   {
        Write-Host "Su dung: .\xh {start|stop|restart|status|logs|test} [redis|agent|all]"
        Write-Host "Vi du:"
        Write-Host "  .\xh start          # Khoi dong Redis + Agent Server"
        Write-Host "  .\xh start redis    # Chi khoi dong Redis Docker"
        Write-Host "  .\xh start agent    # Chi khoi dong Agent Server (chay ngam)"
        Write-Host "  .\xh stop           # Tat tat ca dich vu"
        Write-Host "  .\xh restart        # Khoi dong lai tat ca dich vu"
        Write-Host "  .\xh status         # Xem trang thai tat ca dich vu"
        Write-Host "  .\xh logs agent     # Xem log thoi gian thuc cua Agent Server"
        Write-Host "  .\xh logs redis     # Xem log thoi gian thuc cua Redis"
        Write-Host "  .\xh test           # Chay bo kiem thu pytest"
    }
}
