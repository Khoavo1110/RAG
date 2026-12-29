param([switch]$FunctionsOnly)

function Get-NoriProcessIdentity {
    param([int]$ProcessId, [string]$Kind, [string]$Root)
    $proc = Get-CimInstance Win32_Process -Filter "ProcessId = $ProcessId" -ErrorAction SilentlyContinue
    if (!$proc -or !$proc.ExecutablePath -or !$proc.CommandLine -or !$proc.CreationDate) { return $null }
    $command = $proc.CommandLine.Replace('/', '\')
    $rootPath = [IO.Path]::GetFullPath($Root).TrimEnd('\')
    $executable = [IO.Path]::GetFileName($proc.ExecutablePath)
    if ($Kind -eq 'backend') {
        $rootArgument = '--app-dir\s+"?' + [regex]::Escape($rootPath) + '"?(?=\s|$)'
        if ($executable -notmatch '^python(?:w)?\.exe$' -or
            $command -notmatch '(?:^|\s)-m\s+uvicorn\s+backend\.app\.main:app(?:\s|$)' -or
            $command -notmatch $rootArgument) { return $null }
    } elseif ($Kind -eq 'frontend') {
        $vite = [regex]::Escape((Join-Path $rootPath 'frontend\node_modules\vite\bin\vite.js'))
        if ($executable -ne 'node.exe' -or $command -notmatch ('(?:^|[\s"])' + $vite + '(?=[\s"]|$)')) { return $null }
    } else { return $null }
    return [pscustomobject]@{
        id = [int]$proc.ProcessId; kind = $Kind
        executable = $proc.ExecutablePath; command_line = $proc.CommandLine
        creation_utc = ([datetime]$proc.CreationDate).ToUniversalTime().ToString('o')
    }
}

function Stop-NoriOwnedProcess {
    param($Identity, [string]$Root)
    if (!$Identity -or !$Identity.creation_utc -or !$Identity.executable -or !$Identity.command_line) { return $false }
    $current = Get-NoriProcessIdentity -ProcessId $Identity.id -Kind $Identity.kind -Root $Root
    if (!$current) { return $false }
    if ($current.creation_utc -ne $Identity.creation_utc -or
        $current.executable -ne $Identity.executable -or $current.command_line -cne $Identity.command_line) {
        Write-Warning "PID $($Identity.id) has changed identity; leaving it running."
        return $false
    }
    Stop-Process -Id $Identity.id -Force -ErrorAction Stop
    return $true
}

function Get-NoriSpawnedIdentities {
    param([int]$LauncherId, [string]$Kind, [string]$Root, [datetime]$StartedUtc)
    $queue = [Collections.Generic.Queue[int]]::new()
    $queue.Enqueue($LauncherId)
    $seen = @{}
    while ($queue.Count -gt 0) {
        $candidateId = $queue.Dequeue()
        if ($seen.ContainsKey($candidateId)) { continue }
        $seen[$candidateId] = $true
        $identity = Get-NoriProcessIdentity -ProcessId $candidateId -Kind $Kind -Root $Root
        if ($identity -and [datetime]$identity.creation_utc -ge $StartedUtc) { $identity }
        foreach ($child in @(Get-CimInstance Win32_Process -Filter "ParentProcessId = $candidateId" -ErrorAction SilentlyContinue)) {
            if ($child -and $child.CreationDate -and ([datetime]$child.CreationDate).ToUniversalTime() -ge $StartedUtc) {
                $queue.Enqueue([int]$child.ProcessId)
            }
        }
    }
}

if ($FunctionsOnly) { return }
$ErrorActionPreference = 'Stop'
$projectRoot = $PSScriptRoot
$pidFile = Join-Path $projectRoot 'data/nori-run/processes.json'
if (!(Test-Path -LiteralPath $pidFile)) {
    Write-Host 'No saved Nori process identities. No processes were stopped.'
    return
}
try {
    $record = Get-Content -LiteralPath $pidFile -Raw | ConvertFrom-Json
    if ($record.root -ne $projectRoot -or $record.version -ne 2) {
        Write-Warning 'Unverified or legacy process record; no processes were stopped.'
        return
    }
    $remaining = @()
    foreach ($identity in @($record.processes)) {
        try {
            if (Stop-NoriOwnedProcess -Identity $identity -Root $projectRoot) {
                Write-Host "Stopped Nori $($identity.kind) (PID $($identity.id))."
            } elseif (Get-CimInstance Win32_Process -Filter "ProcessId = $($identity.id)" -ErrorAction SilentlyContinue) {
                $remaining += $identity
            }
        } catch {
            $remaining += $identity
            Write-Warning "Could not stop saved Nori process $($identity.id): $($_.Exception.Message)"
        }
    }
    if ($remaining.Count) {
        $record.processes = @($remaining)
        $record | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $pidFile -Encoding UTF8
    } else { Remove-Item -LiteralPath $pidFile -Force }
} catch { Write-Warning "Could not read Nori process record: $($_.Exception.Message)" }
Write-Host 'Data containers are unchanged.'
