"""Exercise Windows startup scripts with fake OS/process/Docker commands only."""
from pathlib import Path
import shutil
import subprocess
import uuid

import pytest


ROOT = Path(__file__).resolve().parents[2]
POWERSHELL = shutil.which("powershell")
pytestmark = pytest.mark.skipif(not POWERSHELL, reason="Windows PowerShell required")


@pytest.fixture
def tmp_path():
    # Avoid pytest's ACL-sensitive temporary-directory management on this host.
    folder = ROOT / "artifacts" / f"agentic-startup-fixture-{uuid.uuid4().hex}"
    folder.mkdir(mode=0o777)
    try:
        yield folder
    finally:
        shutil.rmtree(folder)


def run_script(tmp_path, setup, script):
    for name in ("start-nori.ps1", "stop-nori.ps1"):
        shutil.copy2(ROOT / name, tmp_path / name)
    python = tmp_path / ".venv/Scripts/python.exe"
    vite = tmp_path / "frontend/node_modules/vite/bin/vite.js"
    for path in (python, vite):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    harness = tmp_path / "harness.ps1"
    harness.write_text("$ErrorActionPreference='Stop'\n[Console]::OutputEncoding=[Text.UTF8Encoding]::new()\n" + setup + "\n" + script, encoding="utf-8-sig")
    result = subprocess.run([POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(harness)],
                            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20, cwd=tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def test_conflicting_app_port_prevents_docker_mutation(tmp_path):
    output = run_script(tmp_path, """
function docker { Write-Output 'DOCKER_CALLED'; $global:LASTEXITCODE=0 }
function Get-NetTCPConnection { [pscustomobject]@{OwningProcess=999} }
function Get-Command { [pscustomobject]@{Source='mock-node.exe'} }
function Start-Process { throw 'REAL_PROCESS_FORBIDDEN' }
""", "try { & ./start-nori.ps1 } catch { Write-Output $_.Exception.Message }")
    assert "DOCKER_CALLED" not in output
    assert "8000" in output


def test_stop_does_not_kill_foreign_listener_or_recycled_pid(tmp_path):
    output = run_script(tmp_path, """
$dir=New-Item -ItemType Directory -Force data/nori-run
@{root=$PWD.Path; backend=123; frontend=456} | ConvertTo-Json | Set-Content data/nori-run/processes.json
function Get-Process { [pscustomobject]@{Id=123;ProcessName='python'} }
function Get-NetTCPConnection { [pscustomobject]@{OwningProcess=123} }
function Get-CimInstance { [pscustomobject]@{ProcessId=123;Name='python.exe';ExecutablePath='C:\\foreign\\python.exe';CommandLine='python foreign.py';CreationDate=[datetime]'2026-01-01'} }
function Stop-Process { Write-Output 'STOP_CALLED' }
""", "& ./stop-nori.ps1")
    assert "STOP_CALLED" not in output


def test_failed_database_readiness_never_launches_apps(tmp_path):
    output = run_script(tmp_path, """
function Get-NetTCPConnection { }
function Get-Command { [pscustomobject]@{Source='mock-node.exe'} }
function docker { if (($args -join ' ') -match 'pg_isready') { $global:LASTEXITCODE=1 } else { $global:LASTEXITCODE=0 } }
function Start-Sleep { }
function Start-Process { Write-Output 'APP_LAUNCHED'; throw 'REAL_PROCESS_FORBIDDEN' }
""", "try { & ./start-nori.ps1 } catch { Write-Output $_.Exception.Message }")
    assert "APP_LAUNCHED" not in output
    assert "PostgreSQL" in output


def test_stop_checks_creation_time_even_for_matching_project_command(tmp_path):
    output = run_script(tmp_path, """
. ./stop-nori.ps1 -FunctionsOnly
$global:created=[datetime]'2026-01-01'
$global:command='python.exe -m uvicorn backend.app.main:app --app-dir "'+$PWD.Path+'" --port 8000'
function Get-CimInstance { [pscustomobject]@{ProcessId=123;ExecutablePath='C:\\Python\\python.exe';CommandLine=$global:command;CreationDate=$global:created} }
function Stop-Process { Write-Host 'STOP_CALLED' }
$identity=Get-NoriProcessIdentity -ProcessId 123 -Kind backend -Root $PWD.Path
if (!$identity) { throw 'Valid owned process was not recognized' }
$global:created=[datetime]'2026-01-02'
$stopped=Stop-NoriOwnedProcess -Identity $identity -Root $PWD.Path
if ($stopped) { throw 'Recycled PID was considered stopped' }
""", "Write-Output 'VERIFIED_RECYCLED_GUARD'")
    assert "STOP_CALLED" not in output
    assert "VERIFIED_RECYCLED_GUARD" in output


def test_start_rolls_back_only_spawned_backend_when_frontend_launch_fails(tmp_path):
    output = run_script(tmp_path, """
function Get-NetTCPConnection { }
function Get-Command { [pscustomobject]@{Source='mock-node.exe'} }
function docker { $global:LASTEXITCODE=0 }
$global:launched=0
function Start-Process {
    $global:launched++
    if ($global:launched -gt 1) { throw 'FRONTEND_LAUNCH_FAILED' }
    $global:created=[datetime]::UtcNow
    [pscustomobject]@{Id=123}
}
$global:command='python.exe -m uvicorn backend.app.main:app --app-dir "'+$PWD.Path+'" --port 8000'
function Get-CimInstance {
    param($ClassName,$Filter)
    if ($Filter -like 'ProcessId = 123') {
        [pscustomobject]@{ProcessId=123;ExecutablePath='C:\\Python\\python.exe';CommandLine=$global:command;CreationDate=$global:created}
    }
}
function Stop-Process { param($Id,[switch]$Force) Write-Host "STOPPED_$Id" }
""", "try { & ./start-nori.ps1 } catch { Write-Output $_.Exception.Message }")
    assert "FRONTEND_LAUNCH_FAILED" in output
    assert output.count("STOPPED_123") == 1


def test_compose_local_bindings_and_proxy_timeout():
    compose = (ROOT / "docker-compose.yml").read_text()
    for port in (5432, 7474, 7687, 6379):
        assert f'"127.0.0.1:{port}:{port}"' in compose
    nginx = (ROOT / "frontend/nginx.conf").read_text()
    import re
    assert int(re.search(r"proxy_read_timeout\s+(\d+)s", nginx).group(1)) >= 430


def test_foreign_database_port_blocks_compose_up(tmp_path):
    output = run_script(tmp_path, """
function Get-NetTCPConnection { param($LocalPort) if ($LocalPort -eq 5432) { [pscustomobject]@{OwningProcess=999} } }
function Get-Command { [pscustomobject]@{Source='mock-node.exe'} }
function docker { if ($args -contains 'up') { Write-Output 'DOCKER_UP' }; $global:LASTEXITCODE=1 }
function Start-Process { throw 'REAL_PROCESS_FORBIDDEN' }
""", "try { & ./start-nori.ps1 } catch { Write-Output $_.Exception.Message }")
    assert "DOCKER_UP" not in output
    assert "5432" in output


def test_venv_child_process_is_tracked_when_launcher_has_exited(tmp_path):
    output = run_script(tmp_path, """
. ./stop-nori.ps1 -FunctionsOnly
$global:created=[datetime]'2026-01-02'
$global:command='python.exe -m uvicorn backend.app.main:app --app-dir "'+$PWD.Path+'" --port 8000'
function Get-CimInstance {
    param($ClassName,$Filter)
    if ($Filter -eq 'ParentProcessId = 123' -or $Filter -eq 'ProcessId = 456') {
        [pscustomobject]@{ProcessId=456;ParentProcessId=123;ExecutablePath='C:\\Python\\python.exe';CommandLine=$global:command;CreationDate=$global:created}
    }
}
$owned=@(Get-NoriSpawnedIdentities -LauncherId 123 -Kind backend -Root $PWD.Path -StartedUtc ([datetime]'2026-01-01'))
if ($owned.Count -ne 1 -or $owned[0].id -ne 456) { throw 'Venv listener child was lost' }
""", "Write-Output 'CHILD_TRACKED'")
    assert "CHILD_TRACKED" in output


def test_ready_start_saves_verifiable_process_identities(tmp_path):
    output = run_script(tmp_path, """
$global:launched=0
$global:processes=@{}
function Get-Command { [pscustomobject]@{Source='mock-node.exe'} }
function docker { $global:LASTEXITCODE=0 }
function Start-Process {
    $global:launched++
    $processNumber=100+$global:launched
    if ($global:launched -eq 1) {
        $command='python.exe -m uvicorn backend.app.main:app --app-dir "'+$PWD.Path+'" --port 8000'
        $executable='C:\\Python\\python.exe'
    } else {
        $command='node.exe "'+$PWD.Path+'\\frontend\\node_modules\\vite\\bin\\vite.js" --port 5173'
        $executable='C:\\Node\\node.exe'
    }
    $global:processes[$processNumber]=[pscustomobject]@{ProcessId=$processNumber;ExecutablePath=$executable;CommandLine=$command;CreationDate=[datetime]::UtcNow}
    [pscustomobject]@{Id=$processNumber}
}
function Get-CimInstance {
    param($ClassName,$Filter)
    if ($Filter -match '^ProcessId = (\\d+)$') { $global:processes[[int]$Matches[1]] }
}
function Get-NetTCPConnection {
    param($LocalPort)
    if ($global:launched -eq 2 -and $LocalPort -eq 8000) { [pscustomobject]@{OwningProcess=101} }
    if ($global:launched -eq 2 -and $LocalPort -eq 5173) { [pscustomobject]@{OwningProcess=102} }
}
function Invoke-RestMethod { [pscustomobject]@{status='degraded'} }
function Invoke-WebRequest { [pscustomobject]@{StatusCode=200} }
function Start-Sleep { }
function Stop-Process { throw 'SUCCESS_MUST_NOT_CLEANUP' }
""", """
& ./start-nori.ps1
$saved=Get-Content data/nori-run/processes.json -Raw | ConvertFrom-Json
if ($saved.version -ne 2 -or $saved.processes.Count -ne 2) { throw 'Invalid saved process record' }
foreach ($entry in $saved.processes) { if (!$entry.creation_utc -or !$entry.command_line -or !$entry.executable) { throw 'Missing identity' } }
Write-Output 'IDENTITIES_SAVED'
""")
    assert "IDENTITIES_SAVED" in output
