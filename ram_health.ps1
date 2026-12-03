# RAM Health on Windows: start, stop or open the dashboard, or start it at every sign-in.
# Usage: ram_health.cmd [start|stop|restart|status|version|open|run|log|install|uninstall]
param([string]$Command = "start")
$ErrorActionPreference = "Stop"

$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Port = if ($env:RAMHEALTH_PORT) { [int]$env:RAMHEALTH_PORT } else { 7789 }
$State = if ($env:RAMHEALTH_STATE) { $env:RAMHEALTH_STATE } else { Join-Path $env:LOCALAPPDATA "RAM Health" }
$Log = Join-Path $State "server.log"
$Url = "http://localhost:$Port"
$RunKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"
$RunName = "RAM Health"
New-Item -ItemType Directory -Force $State | Out-Null

# python.exe for the foreground, pythonw.exe (no console window) for the background. The Microsoft Store's
# stand-ins in WindowsApps only offer to install Python, so a real one is preferred.
function Find-Python([string]$Exe) {
    $found = Get-Command $Exe -All -ErrorAction SilentlyContinue | Where-Object { $_.Source -notlike "*\WindowsApps\*" }
    if ($found) { return @($found)[0].Source }
    $py = Get-Command py -ErrorAction SilentlyContinue
    if ($py) {
        $dir = & py -3 -c "import sys, os; print(os.path.dirname(sys.executable))"
        $candidate = Join-Path $dir $Exe
        if (Test-Path $candidate) { return $candidate }
    }
    throw "Python 3 was not found. Install it from https://www.python.org/downloads/ (tick 'Add python.exe to PATH')."
}

# The pid of the RAM Health server listening on the port, found by the port so a stale record cannot mislead.
function Get-Listener {
    $conns = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
    foreach ($c in @($conns)) {
        $p = Get-CimInstance Win32_Process -Filter "ProcessId = $($c.OwningProcess)" -ErrorAction SilentlyContinue
        if ($p -and ($p.CommandLine -match "ramhealth\.server|ram_health\.pyw")) { return [int]$p.ProcessId }
    }
    return $null
}

function Test-PortTaken { [bool](Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue) }

function Wait-Up {
    for ($i = 0; $i -lt 40; $i++) {
        try {
            Invoke-WebRequest "$Url/api/version" -UseBasicParsing -TimeoutSec 2 | Out-Null
            Write-Output "Started: $Url  (log: $Log)"
            return
        } catch { Start-Sleep -Milliseconds 300 }
    }
    Write-Output "Started, but $Url does not answer yet. Log: $Log"
}

function Start-RamHealth {
    $pid0 = Get-Listener
    if ($pid0) { Write-Output "Already running (pid $pid0): $Url"; return }
    if (Test-PortTaken) { throw "Port $Port is used by another program. Set RAMHEALTH_PORT to another port." }
    $pyw = Find-Python "pythonw.exe"
    Start-Process -FilePath $pyw -ArgumentList "-m", "ramhealth.server" -WorkingDirectory $Here -WindowStyle Hidden
    Wait-Up
}

function Stop-RamHealth {
    $pid0 = Get-Listener
    if (-not $pid0) { Write-Output "Stopped."; return }
    Stop-Process -Id $pid0 -Force
    Write-Output "Stopped."
}

switch ($Command) {
    "start" { Start-RamHealth }
    "stop" { Stop-RamHealth }
    "restart" { Stop-RamHealth; Start-Sleep -Milliseconds 500; Start-RamHealth }
    "status" {
        $pid0 = Get-Listener
        if ($pid0) {
            $atLogin = if (Get-ItemProperty $RunKey -Name $RunName -ErrorAction SilentlyContinue) { ", starts at sign-in" } else { "" }
            Write-Output "Running (pid $pid0): $Url$atLogin"
            $v = Invoke-RestMethod "$Url/api/version"
            Write-Output "Version $($v.version), build $($v.build)"
            if ($v.stale) { Write-Output "The server code on disk changed: ram_health.cmd restart to load it." }
        } else { Write-Output "Not running."; exit 1 }
    }
    "open" { if (-not (Get-Listener)) { Start-RamHealth }; Start-Process $Url }
    "run" { Set-Location $Here; & (Find-Python "python.exe") -m ramhealth.server }
    "log" { Get-Content $Log -Tail 30 -Wait }
    "version" {
        Set-Location $Here
        & (Find-Python "python.exe") -B -c "from ramhealth import version as v; i = v.build_info(); print('%s (build %s, code on disk)' % (i['version'], i['build']))"
    }
    "install" {
        $pyw = Find-Python "pythonw.exe"
        $script = Join-Path $Here "ram_health.pyw"
        Set-ItemProperty -Path $RunKey -Name $RunName -Value "`"$pyw`" `"$script`""
        Write-Output "RAM Health now starts at every sign-in (Settings > Apps > Startup lists it)."
        Start-RamHealth
    }
    "uninstall" {
        Remove-ItemProperty -Path $RunKey -Name $RunName -ErrorAction SilentlyContinue
        Write-Output "RAM Health no longer starts at sign-in. It keeps running until 'ram_health.cmd stop' or sign-out."
    }
    default { Write-Output "Usage: ram_health.cmd [start|stop|restart|status|version|open|run|log|install|uninstall]"; exit 2 }
}
