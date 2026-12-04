<#
.SYNOPSIS
  Set up atlas-hostd and atlas-hostd-helper on the Windows LLM desktop via Task Scheduler (Phase 1).

.DESCRIPTION
  Without -Apply or -Remove, prints the current desktop state and what -Apply would change (no changes made).
  With -Apply (requires Administrator):
    1. Copies hostd\config.example.toml to C:\ProgramData\ATLAS\hostd\config.toml (unless it already exists).
    2. Registers two Task Scheduler tasks:
         - ATLAS-hostd        (At startup as SYSTEM, runs whether logged on or not)
         - ATLAS-hostd-helper (At log on of any user, runs in the interactive session)
    3. Disables Windows Fast Startup (HiberbootEnabled=0) and disables "Wake on Pattern Match" on the wired NIC
       so Wake-on-LAN works reliably without spurious wakes (docs/inventory/desktop-2026-11-25.md).
    4. Starts both tasks and checks that 10.77.0.2:8770 answers 403 FORBIDDEN_SOURCE locally.

  With -Remove (requires Administrator): stops and removes both scheduled tasks.

  Windows PowerShell 5.1:
      powershell -NoProfile -ExecutionPolicy Bypass -File .\desktop-hostd.ps1
      powershell -NoProfile -ExecutionPolicy Bypass -File .\desktop-hostd.ps1 -Apply

.PARAMETER Apply
  Install config, register tasks, apply WoL power/NIC settings, and start hostd.

.PARAMETER Remove
  Stop and unregister the ATLAS-hostd and ATLAS-hostd-helper scheduled tasks.

.PARAMETER PythonPath
  Optional explicit path to Python 3.13+ executable.

.PARAMETER ForceConfig
  Overwrite C:\ProgramData\ATLAS\hostd\config.toml from config.example.toml.

.PARAMETER SkipPowerSettings
  Do not modify Fast Startup or NIC Wake on Pattern Match during -Apply.
#>
[CmdletBinding()]
param(
    [switch]$Apply,
    [switch]$Remove,
    [string]$PythonPath = "",
    [switch]$ForceConfig,
    [switch]$SkipPowerSettings
)

$ErrorActionPreference = "Stop"

$TaskService = "ATLAS-hostd"
$TaskHelper = "ATLAS-hostd-helper"
$DataDir = "C:\ProgramData\ATLAS\hostd"
$ConfigDst = Join-Path $DataDir "config.toml"
$LogDir = Join-Path $DataDir "logs"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$HostdRoot = Split-Path -Parent $ScriptDir
$ConfigExample = Join-Path $HostdRoot "config.example.toml"
$RunnerScript = Join-Path $ScriptDir "run_task.py"

function Test-Admin {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    return (New-Object Security.Principal.WindowsPrincipal($id)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Find-Python313Plus([string]$Explicit) {
    $candidates = @()
    if ($Explicit) {
        $candidates += $Explicit
    } else {
        $candidates += @(
            "C:\Python313\python.exe",
            "C:\Python314\python.exe",
            "C:\Program Files\Python313\python.exe",
            "C:\Program Files\Python314\python.exe"
        )
        foreach ($cmdName in @("python.exe", "python3.exe")) {
            $cmd = Get-Command $cmdName -ErrorAction SilentlyContinue
            if ($cmd) { $candidates += $cmd.Source }
        }
    }
    foreach ($cand in ($candidates | Select-Object -Unique)) {
        if (-not (Test-Path $cand)) { continue }
        try {
            $ok = & $cand -c "import sys; print(int(sys.version_info >= (3, 13)), f'{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}')" 2>$null
            if ($LASTEXITCODE -eq 0 -and $ok -match '^1 (\S+)$') {
                return @{ Path = $cand; Version = $Matches[1] }
            }
        } catch {
            continue
        }
    }
    return $null
}

function Get-WiredNic {
    $adapters = @(Get-NetAdapter -Physical -ErrorAction SilentlyContinue | Where-Object {
        $_.Status -eq "Up" -and $_.MediaType -eq "802.3" -and $_.InterfaceDescription -notmatch "Virtual|Hyper-V|WireGuard|TAP|VPN"
    })
    return $adapters
}

function Show-Status {
    Write-Output "=== ATLAS Desktop Hostd Status ==="
    Write-Output ("Hostd repo root : {0}" -f $HostdRoot)
    Write-Output ("Runtime config  : {0} ({1})" -f $ConfigDst, $(if (Test-Path $ConfigDst) { "present" } else { "missing" }))

    $py = Find-Python313Plus $PythonPath
    if ($py) {
        Write-Output ("Python 3.13+    : {0} ({1})" -f $py.Path, $py.Version)
    } else {
        Write-Output "Python 3.13+    : NOT FOUND"
    }

    $wg = Get-NetIPAddress -IPAddress "10.77.0.2" -ErrorAction SilentlyContinue
    Write-Output ("WireGuard 10.77.0.2 : {0}" -f $(if ($wg) { "up ($($wg.InterfaceAlias))" } else { "NOT UP" }))

    $pwrKey = "HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager\Power"
    $hiberboot = (Get-ItemProperty -Path $pwrKey -Name "HiberbootEnabled" -ErrorAction SilentlyContinue).HiberbootEnabled
    Write-Output ("Fast Startup    : {0}" -f $(if ($hiberboot -eq 0) { "OFF (good)" } elseif ($null -eq $hiberboot) { "unknown" } else { "ON (turn off for WoL)" }))

    foreach ($nic in (Get-WiredNic)) {
        $wopm = Get-NetAdapterAdvancedProperty -Name $nic.Name -DisplayName "Wake on Pattern Match" -ErrorAction SilentlyContinue
        $womp = Get-NetAdapterAdvancedProperty -Name $nic.Name -DisplayName "Wake on Magic Packet" -ErrorAction SilentlyContinue
        Write-Output ("Wired NIC       : {0} ({1}) MAC={2}" -f $nic.Name, $nic.InterfaceDescription, $nic.MacAddress)
        Write-Output ("  Magic Packet  : {0} | Pattern Match: {1}" -f $womp.DisplayValue, $wopm.DisplayValue)
    }

    foreach ($tName in @($TaskService, $TaskHelper)) {
        $t = Get-ScheduledTask -TaskName $tName -ErrorAction SilentlyContinue
        if ($t) {
            $info = Get-ScheduledTaskInfo -TaskName $tName -ErrorAction SilentlyContinue
            Write-Output ("Task {0,-18}: {1} (last result: {2})" -f $tName, $t.State, $info.LastTaskResult)
        } else {
            Write-Output ("Task {0,-18}: not registered" -f $tName)
        }
    }
}

if ($Apply -and $Remove) { throw "Use -Apply or -Remove, not both." }

if ($Remove) {
    if (-not (Test-Admin)) { throw "Run this in an administrator PowerShell." }
    foreach ($tName in @($TaskHelper, $TaskService)) {
        $t = Get-ScheduledTask -TaskName $tName -ErrorAction SilentlyContinue
        if ($t) {
            Stop-ScheduledTask -TaskName $tName -ErrorAction SilentlyContinue
            Unregister-ScheduledTask -TaskName $tName -Confirm:$false
            Write-Output "Removed scheduled task $tName."
        } else {
            Write-Output "Scheduled task $tName is not registered."
        }
    }
    return
}

if (-not $Apply) {
    Show-Status
    Write-Output ""
    Write-Output "Dry run complete. Re-run with -Apply in an Administrator PowerShell to install and start."
    return
}

if (-not (Test-Admin)) { throw "Run -Apply in an administrator PowerShell." }

$pyInfo = Find-Python313Plus $PythonPath
if (-not $pyInfo) { throw "Python 3.13+ not found. Pass -PythonPath <path to python.exe>." }
if (-not (Test-Path $ConfigExample)) { throw "Missing $ConfigExample" }
if (-not (Test-Path $RunnerScript)) { throw "Missing $RunnerScript" }

# 1. Runtime directories & config.toml
New-Item -ItemType Directory -Path $DataDir -Force | Out-Null
New-Item -ItemType Directory -Path $LogDir -Force | Out-Null
if ($ForceConfig -or -not (Test-Path $ConfigDst)) {
    Copy-Item -Path $ConfigExample -Destination $ConfigDst -Force
    Write-Output "Installed $ConfigDst"
} else {
    Write-Output "Keeping existing $ConfigDst"
}

# 2. Scheduled Task: ATLAS-hostd (SYSTEM, AtStartup)
$svcAction = New-ScheduledTaskAction `
    -Execute $pyInfo.Path `
    -Argument ('-u "{0}" service "{1}" "{2}"' -f $RunnerScript, $ConfigDst, (Join-Path $LogDir "hostd.log")) `
    -WorkingDirectory $HostdRoot
$svcTrigger = New-ScheduledTaskTrigger -AtStartup
$svcPrincipal = New-ScheduledTaskPrincipal -UserId "NT AUTHORITY\SYSTEM" -LogonType ServiceAccount -RunLevel Highest
$svcSettings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Days 0) `
    -RestartCount 5 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew `
    -StartWhenAvailable

Register-ScheduledTask -TaskName $TaskService -Action $svcAction -Trigger $svcTrigger -Principal $svcPrincipal -Settings $svcSettings -Force | Out-Null
Write-Output "Registered scheduled task $TaskService."

# 3. Scheduled Task: ATLAS-hostd-helper (interactive user session, AtLogOn)
$hlpAction = New-ScheduledTaskAction `
    -Execute $pyInfo.Path `
    -Argument ('-u "{0}" helper "{1}" "{2}"' -f $RunnerScript, $ConfigDst, (Join-Path $LogDir "helper.log")) `
    -WorkingDirectory $HostdRoot
$hlpTrigger = New-ScheduledTaskTrigger -AtLogOn
$hlpPrincipal = New-ScheduledTaskPrincipal -GroupId "BUILTIN\Users" -RunLevel Limited
$hlpSettings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Days 0) `
    -RestartCount 5 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew

Register-ScheduledTask -TaskName $TaskHelper -Action $hlpAction -Trigger $hlpTrigger -Principal $hlpPrincipal -Settings $hlpSettings -Force | Out-Null
Write-Output "Registered scheduled task $TaskHelper."

# 4. WoL prerequisites
if (-not $SkipPowerSettings) {
    $pwrKey = "HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager\Power"
    $curHiber = (Get-ItemProperty -Path $pwrKey -Name "HiberbootEnabled" -ErrorAction SilentlyContinue).HiberbootEnabled
    if ($curHiber -ne 0) {
        Set-ItemProperty -Path $pwrKey -Name "HiberbootEnabled" -Value 0 -Type DWord
        Write-Output "Disabled Fast Startup (HiberbootEnabled = 0)."
    } else {
        Write-Output "Fast Startup already OFF."
    }
    foreach ($nic in (Get-WiredNic)) {
        $wopm = Get-NetAdapterAdvancedProperty -Name $nic.Name -DisplayName "Wake on Pattern Match" -ErrorAction SilentlyContinue
        if ($wopm -and $wopm.DisplayValue -ne "Disabled") {
            Set-NetAdapterAdvancedProperty -Name $nic.Name -DisplayName "Wake on Pattern Match" -DisplayValue "Disabled"
            Write-Output "Disabled Wake on Pattern Match on $($nic.Name)."
        }
    }
}

# 5. Start tasks and check local probe
Stop-ScheduledTask -TaskName $TaskService -ErrorAction SilentlyContinue
Stop-ScheduledTask -TaskName $TaskHelper -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 500
Start-ScheduledTask -TaskName $TaskService
Start-ScheduledTask -TaskName $TaskHelper
Start-Sleep -Seconds 2

Write-Output ""
Show-Status

Write-Output ""
Write-Output "Checking local hostd listener on http://10.77.0.2:8770/v1/health (expect HTTP 403 FORBIDDEN_SOURCE)..."
try {
    $resp = Invoke-WebRequest -Uri "http://10.77.0.2:8770/v1/health" -UseBasicParsing -TimeoutSec 3
    Write-Output "Unexpected status: $($resp.StatusCode)"
} catch [System.Net.WebException] {
    $r = $_.Exception.Response
    if ($r -and [int]$r.StatusCode -eq 403) {
        Write-Output "OK: hostd answered 403 FORBIDDEN_SOURCE to local probe (bound to 10.77.0.2:8770, enforcing Pi-only source check)."
    } else {
        Write-Warning "Local probe did not get 403: $($_.Exception.Message). Check $LogDir\hostd.log"
    }
}
