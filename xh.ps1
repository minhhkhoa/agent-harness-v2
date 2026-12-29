#//- xh.ps1 - script quản lý toàn bộ service dev local của agent-harness-v2 trên windows
#//- sử dụng: .\xh <lệnh> [service] hoặc .\xh.bat <lệnh> [service]
#//- các lệnh: start | stop | restart | status | logs | test
#//- các service: redis | mysql | ragflow | knowledge | mock | agent | all

$ROOT = $PSScriptRoot
if (-not $ROOT) {
    $ROOT = (Get-Location).Path
}

$RUN = Join-Path $ROOT ".devrun"
if (-not (Test-Path $RUN)) {
    New-Item -ItemType Directory -Path $RUN -Force | Out-Null
}

$AGENT_DIR = Join-Path $ROOT "apps\agent-server"
$KNOWLEDGE_DIR = Join-Path $ROOT "apps\knowledge-server"
$RAGFLOW_DIR = Join-Path $ROOT "infra\ragflow-docker"

$AGENT_PORT = 8000
$KNOWLEDGE_PORT = 4008
$MOCK_PORT = 9001
$REDIS_PORT = 6379
$MYSQL_PORT = 3303
$RAGFLOW_PORT = 9380

$REDIS_CONTAINER = "agent-harness-v2-redis"
$MYSQL_CONTAINER = "agent-harness-v2-mysql"
$RAGFLOW_CONTAINER = "agent-harness-v2-ragflow-server"
$AGENT_CONTAINER = "agent-harness-v2-agent-server"
$KNOWLEDGE_CONTAINER = "agent-harness-v2-knowledge-server"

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

#//- trích xuất cấu hình mysql và cổng từ apps/knowledge-server/.env nếu có
$knowledgeEnvFile = Join-Path $KNOWLEDGE_DIR ".env"
$MYSQL_PASSWORD_VAL = $env:MYSQL_PASSWORD
$MYSQL_DATABASE_VAL = if ($env:MYSQL_DATABASE) { $env:MYSQL_DATABASE } else { "agent_brain_db" }
if (Test-Path $knowledgeEnvFile) {
    Get-Content $knowledgeEnvFile | ForEach-Object {
        $line = $_.Trim()
        if ($line -match "^(KNOWLEDGE_PORT|PORT)\s*=\s*(\d+)") {
            $KNOWLEDGE_PORT = [int]$matches[2]
        }
        if ($line -match "^MYSQL_PORT\s*=\s*(\d+)") {
            $MYSQL_PORT = [int]$matches[1]
        }
        if ($line -match "^MYSQL_PASSWORD\s*=\s*(.+)$" -and -not $MYSQL_PASSWORD_VAL) {
            $MYSQL_PASSWORD_VAL = $matches[1].Trim().Trim('"').Trim("'")
        }
        if ($line -match "^MYSQL_DATABASE\s*=\s*(.+)$") {
            $MYSQL_DATABASE_VAL = $matches[1].Trim().Trim('"').Trim("'")
        }
    }
}

#//- trích xuất cổng ragflow từ infra/ragflow-docker/.env nếu có
$ragflowEnvFile = Join-Path $RAGFLOW_DIR ".env"
if (Test-Path $ragflowEnvFile) {
    Get-Content $ragflowEnvFile | ForEach-Object {
        $line = $_.Trim()
        if ($line -match "^SVR_WEB_HTTP_PORT\s*=\s*(\d+)") {
            $RAGFLOW_PORT = [int]$matches[1]
        }
    }
}

#//- tìm python executable ưu tiên venv của từng app rồi mới fallback python hệ thống
function Resolve-Python($appDir) {
    $venvApp = Join-Path $appDir ".venv\Scripts\python.exe"
    $venvRoot = Join-Path $ROOT ".venv\Scripts\python.exe"
    if (Test-Path $venvApp) { return $venvApp }
    if (Test-Path $venvRoot) { return $venvRoot }
    return "python"
}

$PythonExe = Resolve-Python $AGENT_DIR
$KnowledgePythonExe = Resolve-Python $KNOWLEDGE_DIR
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
        Write-Host "  $($name.PadRight(9)): TAT"
    } else {
        Write-Host "  $($name.PadRight(9)): (khong chay)"
    }
}

# ========================================================
# 1. HA TANG DOCKER (Redis, MySQL, RAGFlow)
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
            Write-Host "  redis    : BAT (:$REDIS_PORT $REDIS_CONTAINER)"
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

function Start-MySql {
    if (-not (Docker-Up)) {
        Write-Host "  mysql    : Loi -- Docker daemon chua chay (mo Docker Desktop)"
        return
    }
    if (Port-Up $MYSQL_PORT -or (Container-Running $MYSQL_CONTAINER)) {
        Write-Host "  mysql    : da chay (:$MYSQL_PORT)"
        return
    }
    if (-not $MYSQL_PASSWORD_VAL) {
        Write-Host "  mysql    : Bo qua -- chua co MYSQL_PASSWORD trong apps\knowledge-server\.env"
        return
    }
    Push-Location $ROOT
    try {
        $env:MYSQL_PASSWORD = $MYSQL_PASSWORD_VAL
        $env:MYSQL_DATABASE = $MYSQL_DATABASE_VAL
        $env:MYSQL_PORT = "$MYSQL_PORT"
        docker compose --profile rag up -d mysql > $null 2>&1
    } finally {
        Pop-Location
    }
    for ($i = 0; $i -lt 20; $i++) {
        Start-Sleep -Seconds 1
        if (Port-Up $MYSQL_PORT -or (Container-Running $MYSQL_CONTAINER)) {
            Write-Host "  mysql    : BAT (:$MYSQL_PORT $MYSQL_CONTAINER)"
            return
        }
    }
    Write-Host "  mysql    : dang khoi dong (:$MYSQL_PORT) -- .\xh logs mysql"
}

function Stop-MySql {
    if (-not (Docker-Up)) { return }
    Push-Location $ROOT
    try {
        docker compose --profile rag stop mysql > $null 2>&1
    } finally {
        Pop-Location
    }
    Write-Host "  mysql    : TAT"
}

function Start-Ragflow {
    if (-not (Docker-Up)) {
        Write-Host "  ragflow  : Loi -- Docker daemon chua chay (mo Docker Desktop)"
        return
    }
    if (Container-Running $RAGFLOW_CONTAINER) {
        Write-Host "  ragflow  : da chay (:$RAGFLOW_PORT)"
        return
    }
    if (-not (Test-Path $ragflowEnvFile)) {
        Write-Host "  ragflow  : Bo qua -- chua co infra\ragflow-docker\.env (copy tu .env.example)"
        return
    }
    Push-Location $RAGFLOW_DIR
    try {
        docker compose --profile cpu --profile elasticsearch up -d > $null 2>&1
    } finally {
        Pop-Location
    }
    for ($i = 0; $i -lt 15; $i++) {
        Start-Sleep -Seconds 1
        if (Container-Running $RAGFLOW_CONTAINER) {
            Write-Host "  ragflow  : BAT (:$RAGFLOW_PORT $RAGFLOW_CONTAINER)"
            return
        }
    }
    Write-Host "  ragflow  : dang khoi dong (:$RAGFLOW_PORT) -- .\xh logs ragflow"
}

function Stop-Ragflow {
    if (-not (Docker-Up)) { return }
    if (-not (Test-Path $ragflowEnvFile)) {
        Write-Host "  ragflow  : (khong chay)"
        return
    }
    Push-Location $RAGFLOW_DIR
    try {
        docker compose --profile cpu --profile elasticsearch stop > $null 2>&1
    } finally {
        Pop-Location
    }
    Write-Host "  ragflow  : TAT"
}

# ========================================================
# 2. DICH VU LOCAL HOT-RELOAD (Knowledge, Mock, Agent)
# ========================================================

function Start-Knowledge {
    if (Container-Running $KNOWLEDGE_CONTAINER) {
        Write-Host "  knowledge: da chay trong Docker (:$KNOWLEDGE_PORT)"
        return
    }
    if (Port-Up $KNOWLEDGE_PORT) {
        Write-Host "  knowledge: da chay (:$KNOWLEDGE_PORT)"
        return
    }
    if (-not (Test-Path $knowledgeEnvFile)) {
        Write-Host "  knowledge: Bo qua -- chua co apps\knowledge-server\.env (copy tu .env.example)"
        return
    }
    $cmd = "$(Quote-CmdArg $KnowledgePythonExe) -m uvicorn main:app --reload --host 0.0.0.0 --port $KNOWLEDGE_PORT"
    Start-CmdBackground "knowledge" $KNOWLEDGE_DIR $cmd | Out-Null

    for ($i = 0; $i -lt 15; $i++) {
        Start-Sleep -Seconds 1
        if (Port-Up $KNOWLEDGE_PORT) {
            Write-Host "  knowledge: BAT (:$KNOWLEDGE_PORT Knowledge Server [Local])"
            return
        }
    }
    Write-Host "  knowledge: dang khoi dong (:$KNOWLEDGE_PORT) -- .\xh logs knowledge"
}

function Stop-Knowledge {
    if (Docker-Up -and (Container-Running $KNOWLEDGE_CONTAINER)) {
        Push-Location $ROOT
        try {
            docker compose --profile rag stop knowledge-server > $null 2>&1
        } finally {
            Pop-Location
        }
        Write-Host "  knowledge: TAT (Docker)"
        return
    }
    Stop-Pid "knowledge" $KNOWLEDGE_PORT
}

function Start-Agent {
    if (Docker-Up -and (Container-Running $AGENT_CONTAINER)) {
        #//- tat container docker dang chiem cong 8000 va doi cong giai phong truoc khi chay ban local
        Push-Location $ROOT
        try {
            docker compose stop agent-server > $null 2>&1
        } finally {
            Pop-Location
        }
        for ($i = 0; $i -lt 5; $i++) {
            if (-not (Port-Up $AGENT_PORT)) { break }
            Start-Sleep -Seconds 1
        }
    }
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
    if (Docker-Up -and (Container-Running $AGENT_CONTAINER)) {
        Push-Location $ROOT
        try {
            docker compose stop agent-server > $null 2>&1
        } finally {
            Pop-Location
        }
        Write-Host "  agent    : TAT (Docker)"
        return
    }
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
        Write-Host "  [Docker] redis            : . BAT :$REDIS_PORT ($REDIS_CONTAINER)"
    } else {
        Write-Host "  [Docker] redis            : o tat (:$REDIS_PORT)"
    }
    if (Port-Up $MYSQL_PORT -or (Container-Running $MYSQL_CONTAINER)) {
        Write-Host "  [Docker] mysql            : . BAT :$MYSQL_PORT ($MYSQL_CONTAINER)"
    } else {
        Write-Host "  [Docker] mysql            : o tat (:$MYSQL_PORT)"
    }
    if (Container-Running $RAGFLOW_CONTAINER) {
        Write-Host "  [Docker] ragflow          : . BAT :$RAGFLOW_PORT ($RAGFLOW_CONTAINER)"
    } else {
        Write-Host "  [Docker] ragflow          : o tat (:$RAGFLOW_PORT)"
    }
    if (Port-Up $KNOWLEDGE_PORT) {
        Write-Host "  [Local]  knowledge-server : . BAT :$KNOWLEDGE_PORT (http://localhost:$KNOWLEDGE_PORT/health)"
    } else {
        Write-Host "  [Local]  knowledge-server : o tat (:$KNOWLEDGE_PORT)"
    }
    if (Port-Up $MOCK_PORT) {
        Write-Host "  [Local]  mock-tools       : . BAT :$MOCK_PORT (http://localhost:$MOCK_PORT/health)"
    } else {
        Write-Host "  [Local]  mock-tools       : o tat (:$MOCK_PORT)"
    }
    if (Port-Up $AGENT_PORT) {
        Write-Host "  [Local]  agent-server     : . BAT :$AGENT_PORT (Playground: http://localhost:$AGENT_PORT/playground | Docs: http://localhost:$AGENT_PORT/docs)"
    } else {
        Write-Host "  [Local]  agent-server     : o tat (:$AGENT_PORT)"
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
        { $_ -in "knowledge", "ks" } {
            $f = Join-Path $RUN "knowledge.log"
            if (Test-Path $f) {
                Write-Host "-> Dang theo doi logs cua Knowledge Server (Ctrl+C de thoat)..."
                Get-Content $f -Wait -Tail 30
            } else {
                Write-Host "Chua co file log: $f"
            }
        }
        "redis" {
            if (Docker-Up) {
                Push-Location $ROOT
                try { docker compose logs -f redis } finally { Pop-Location }
            } else { Write-Host "Docker daemon chua chay." }
        }
        "mysql" {
            if (Docker-Up) {
                Push-Location $ROOT
                try { docker compose --profile rag logs -f mysql } finally { Pop-Location }
            } else { Write-Host "Docker daemon chua chay." }
        }
        { $_ -in "ragflow", "rag" } {
            if (Docker-Up -and (Test-Path $ragflowEnvFile)) {
                Push-Location $RAGFLOW_DIR
                try { docker compose --profile cpu --profile elasticsearch logs -f ragflow-cpu } finally { Pop-Location }
            } else { Write-Host "Docker daemon chua chay hoac chua co infra\ragflow-docker\.env." }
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
            Write-Host "Logs ho tro: redis | mysql | ragflow | knowledge | mock | agent"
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
            Write-Host "-> 1. Khoi dong Redis Cache (Docker :$REDIS_PORT)..."
            Start-Redis
            Write-Host "-> 2. Khoi dong MySQL Shadow DB (Docker :$MYSQL_PORT)..."
            Start-MySql
            Write-Host "-> 3. Khoi dong RAGFlow Engine (Docker :$RAGFLOW_PORT)..."
            Start-Ragflow
            Write-Host "-> 4. Khoi dong Knowledge Server (Local :$KNOWLEDGE_PORT)..."
            Start-Knowledge
            Write-Host "-> 5. Khoi dong Mock Tools Server (Local :$MOCK_PORT)..."
            Start-Mock
            Write-Host "-> 6. Khoi dong Agent Server (Local :$AGENT_PORT)..."
            Start-Agent
            Write-Host ""
            Show-Status
            Write-Host ""
        } elseif ($action -eq "Stop") {
            Write-Host "[x] Tat toan bo dich vu..."
            Stop-Agent
            Stop-Mock
            Stop-Knowledge
            Stop-Ragflow
            Stop-MySql
            Stop-Redis
            Write-Host "  Toan bo dich vu: DA TAT"
        }
    } else {
        switch ($SVC) {
            "redis"   { & "$action-Redis" }
            "mysql"   { & "$action-MySql" }
            { $_ -in "ragflow", "rag" } { & "$action-Ragflow" }
            { $_ -in "knowledge", "ks" } { & "$action-Knowledge" }
            "mock"    { & "$action-Mock" }
            { $_ -in "agent", "brain", "app" } { & "$action-Agent" }
            default {
                Write-Host "Service khong hop le: $SVC (redis|mysql|ragflow|knowledge|mock|agent|all)"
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
        Write-Host "Su dung: .\xh {start|stop|restart|status|logs|test} [redis|mysql|ragflow|knowledge|mock|agent|all]"
        Write-Host "Vi du:"
        Write-Host "  .\xh start            # Khoi dong toan bo dich vu local + Docker"
        Write-Host "  .\xh start ragflow    # Chi khoi dong cum RAGFlow Docker"
        Write-Host "  .\xh start knowledge  # Chi khoi dong Knowledge Server (local)"
        Write-Host "  .\xh stop             # Tat toan bo dich vu"
        Write-Host "  .\xh restart          # Khoi dong lai toan bo dich vu"
        Write-Host "  .\xh status           # Xem trang thai toan bo dich vu"
        Write-Host "  .\xh logs agent       # Xem log thoi gian thuc cua Agent Server"
        Write-Host "  .\xh test             # Chay bo kiem thu pytest"
    }
}
