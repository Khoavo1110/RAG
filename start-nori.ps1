param([switch]$OpenBrowser)
$ErrorActionPreference = 'Stop'
$projectRoot = $PSScriptRoot
. (Join-Path $projectRoot 'stop-nori.ps1') -FunctionsOnly
$runDir = Join-Path $projectRoot 'data/nori-run'
$pythonExe = Join-Path $projectRoot '.venv/Scripts/python.exe'
$viteScript = Join-Path $projectRoot 'frontend/node_modules/vite/bin/vite.js'
if (!(Test-Path -LiteralPath $pythonExe -PathType Leaf)) { throw 'Missing .venv Python. Install documented dependencies in README_NORI.md first.' }
if (!(Test-Path -LiteralPath $viteScript -PathType Leaf)) { throw 'Missing frontend dependencies. Run npm ci in frontend first.' }
$nodeCommand = Get-Command node -ErrorAction SilentlyContinue
if (!$nodeCommand) { throw 'Node.js is missing from PATH.' }
if (!(Get-Command docker -ErrorAction SilentlyContinue)) { throw 'Docker is missing from PATH.' }
# Check before Docker can create or modify containers.
foreach ($port in @(8000, 5173)) {
    if (Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue) {
        throw "Port $port is in use. Stop its application before starting Nori."
    }
}
foreach ($mapping in @(@('postgres-vector',5432), @('neo4j-graph',7474), @('neo4j-graph',7687), @('redis-queue',6379))) {
    $service = $mapping[0]
    $port = [int]$mapping[1]
    if (Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue) {
        # A running container from this compose project may already own the port.
        # This is inspection only; foreign listeners or unsafe bindings block up.
        $published = @(docker compose -f (Join-Path $projectRoot 'docker-compose.yml') port $service $port 2>$null)
        if ($LASTEXITCODE -ne 0 -or $published -notcontains "127.0.0.1:$port") {
            throw "Data port $port is in use outside this localhost-only Nori compose mapping."
        }
    }
}
New-Item -ItemType Directory -Force -Path $runDir | Out-Null
$pidFile = Join-Path $runDir 'processes.json'
$launchers = @()
$owned = @{}
$startupSucceeded = $false
function Update-SpawnedIdentities {
    foreach ($launcher in $launchers) {
        foreach ($identity in @(Get-NoriSpawnedIdentities -LauncherId $launcher.id -Kind $launcher.kind -Root $projectRoot -StartedUtc $launcher.started)) {
            $owned["$($identity.id):$($identity.creation_utc)"] = $identity
        }
    }
}
function Save-NoriIdentities {
    @{ version=2; root=$projectRoot; processes=@($owned.Values) } |
        ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $pidFile -Encoding UTF8
}
Push-Location $projectRoot
try {
    docker compose up -d
    if ($LASTEXITCODE -ne 0) { throw 'Docker startup failed. Check Docker Desktop.' }
    $databaseReady = $false
    for ($attempt = 0; $attempt -lt 30; $attempt++) {
        docker compose exec -T postgres-vector sh -c 'pg_isready -t 2 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' *> $null
        if ($LASTEXITCODE -eq 0) { $databaseReady = $true; break }
        Start-Sleep -Milliseconds 500
    }
    if (!$databaseReady) { throw 'PostgreSQL did not become ready within 30 probes. No app processes were started.' }
    $started = [datetime]::UtcNow
    $api = Start-Process -FilePath $pythonExe -ArgumentList @('-m','uvicorn','backend.app.main:app','--app-dir', ('"' + $projectRoot + '"'),'--host','127.0.0.1','--port','8000') -WorkingDirectory $projectRoot -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $runDir 'backend.log') -RedirectStandardError (Join-Path $runDir 'backend-error.log')
    $launchers += @{id=$api.Id; kind='backend'; started=$started}
    Update-SpawnedIdentities
    Save-NoriIdentities
    $started = [datetime]::UtcNow
    $web = Start-Process -FilePath $nodeCommand.Source -ArgumentList @(('"' + $viteScript + '"'),'--host','127.0.0.1','--port','5173','--strictPort') -WorkingDirectory (Join-Path $projectRoot 'frontend') -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $runDir 'frontend.log') -RedirectStandardError (Join-Path $runDir 'frontend-error.log')
    $launchers += @{id=$web.Id; kind='frontend'; started=$started}
    $ready = $false
    for ($attempt = 0; $attempt -lt 40; $attempt++) {
        Update-SpawnedIdentities
        Save-NoriIdentities
        try {
            $health = Invoke-RestMethod -Uri 'http://127.0.0.1:8000/api/health' -TimeoutSec 5
            $null = Invoke-WebRequest -Uri 'http://127.0.0.1:5173' -UseBasicParsing -TimeoutSec 3
            # A health response from a different process cannot establish ownership.
            foreach ($port in @(8000, 5173)) {
                $listener = @(Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction Stop)
                if (!$listener.Count) { throw "No listener on $port." }
                foreach ($connection in $listener) {
                    if (!(@($owned.Values | Where-Object { $_.id -eq $connection.OwningProcess }).Count)) {
                        throw "Port $port is owned by an untracked process."
                    }
                }
            }
            $ready = $true
            break
        } catch { Start-Sleep -Milliseconds 500 }
    }
    if (!$ready) { throw "Nori did not become ready. See logs in $runDir." }
    $startupSucceeded = $true
    Write-Host 'Nori: http://127.0.0.1:5173' -ForegroundColor Green
    Write-Host 'API:  http://127.0.0.1:8000/docs'
    Write-Host "Application health: $($health.status). Model connectivity/inference is reported separately by the API."
    if ($OpenBrowser) { Start-Process 'http://127.0.0.1:5173' }
} finally {
    if (!$startupSucceeded) {
        Update-SpawnedIdentities
        foreach ($identity in @($owned.Values)) {
            try { $null = Stop-NoriOwnedProcess -Identity $identity -Root $projectRoot }
            catch { Write-Warning "Cleanup failed for PID $($identity.id). Saved identity retained." }
        }
        if ($owned.Count) { Save-NoriIdentities }
    }
    Pop-Location
}
