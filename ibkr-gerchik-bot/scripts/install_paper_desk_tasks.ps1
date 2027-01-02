<#
.SYNOPSIS
    Register the two Windows Task Scheduler tasks that make the Paper Desk
    LP/PRB bot autonomous: a readiness-gated morning worker launch and a
    readiness-gated evening plan scan.

.DESCRIPTION
    Follows the conventions of scripts/install_windows_scheduled_tasks.ps1
    (namespace guard, timezone + environment safety, verification summary) but
    is deliberately SEPARATE: the IBKR Bot installer requires DRY_RUN_MODE=true
    for its dry-run jobs, while the Paper Desk execution worker requires
    DRY_RUN_MODE=false. The two namespaces must not share an installer.

    Tasks registered (namespace "Paper Desk - *"):
      Paper Desk - Worker
        Weekdays 09:15-10:15 every 15 min. Runs
        `python -m src.paper_desk.services auto-worker`, which re-checks every
        readiness gate (planned session, worker idle, TWS 7497 up, before the
        close) and fails closed. MultipleInstances=IgnoreNew means the first
        successful launch owns the session; later triggers are ignored.
      Paper Desk - Evening Scan
        Weekdays 16:15-20:15 every 30 min. Runs
        `python -m src.paper_desk.services auto-scan`, which skips until the
        bar cache is fresh through today, then runs the nightly plan scan once.

    Both entry points log every decision to runtime/paper_desk/auto.log.

    Run as the current user (Interactive logon, Limited run level). TWS is a
    GUI app in this user's session, so the tasks intentionally run only while
    the user is logged on; no password is stored.

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File scripts/install_paper_desk_tasks.ps1
    # If registration is denied, re-run from an elevated PowerShell.
#>

[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"

function Resolve-ProjectPaths {
    $scriptsDir = Split-Path -Parent $PSCommandPath
    $projectRoot = (Resolve-Path -LiteralPath (Join-Path $scriptsDir "..")).Path
    $tradingAgentRoot = Split-Path -Parent $projectRoot

    $parentPython = Join-Path $tradingAgentRoot ".venv\Scripts\python.exe"
    $localPython = Join-Path $projectRoot ".venv\Scripts\python.exe"
    if (Test-Path -LiteralPath $parentPython) {
        $pythonExecutable = (Resolve-Path -LiteralPath $parentPython).Path
    } elseif (Test-Path -LiteralPath $localPython) {
        $pythonExecutable = (Resolve-Path -LiteralPath $localPython).Path
    } else {
        throw "No project virtual-environment Python found at '$parentPython' or '$localPython'."
    }

    [pscustomobject]@{
        ProjectRoot      = $projectRoot
        PythonExecutable = $pythonExecutable
    }
}

function Assert-TimeZone {
    $tz = Get-TimeZone
    if ($tz.Id -ne "Eastern Standard Time") {
        throw "Windows timezone is '$($tz.Id)'. Task Scheduler triggers use local time and the desk is Eastern-Time based; it must be 'Eastern Standard Time'."
    }
}

function Read-EnvFile {
    param([Parameter(Mandatory = $true)][string]$ProjectRoot)
    $envPath = Join-Path $ProjectRoot ".env"
    if (-not (Test-Path -LiteralPath $envPath)) {
        throw ".env not found at '$envPath'."
    }
    $values = @{}
    Get-Content -LiteralPath $envPath | ForEach-Object {
        if ($_ -match '^\s*([^#][^=]*)=(.*)$') {
            $values[$matches[1].Trim()] = $matches[2].Trim()
        }
    }
    return $values
}

function Assert-EnvironmentSafety {
    param(
        [Parameter(Mandatory = $true)][string]$ProjectRoot
    )
    # The Paper Desk execution worker needs the OPPOSITE of the IBKR Bot dry-run
    # jobs: paper_trading ON and dry_run_mode OFF (broker.connect() refuses otherwise).
    $values = Read-EnvFile -ProjectRoot $ProjectRoot
    if (($values["PAPER_TRADING"] -as [string]).ToLowerInvariant() -ne "true") {
        throw "PAPER_TRADING must be 'true' in .env before installing Paper Desk tasks."
    }
    if (($values["DRY_RUN_MODE"] -as [string]).ToLowerInvariant() -ne "false") {
        throw "DRY_RUN_MODE must be 'false' in .env for the Paper Desk execution worker (broker.connect() refuses in dry-run). Found: '$($values["DRY_RUN_MODE"])'."
    }

    # Paper-execution credentials live in User-scope env (setx); read the LIVE
    # registry value, not this session's (possibly stale) environment.
    $regKey = Get-ItemProperty -Path "HKCU:\Environment" -ErrorAction SilentlyContinue
    $enable = if ($regKey) { ($regKey.PAPER_DESK_ENABLE | Out-String).Trim() } else { "" }
    $account = if ($regKey) { ($regKey.PAPER_DESK_ACCOUNT | Out-String).Trim() } else { "" }
    if ($enable -ne "YES") {
        throw "PAPER_DESK_ENABLE must be 'YES' (User-scope). Found: '$enable'. Run: setx PAPER_DESK_ENABLE YES"
    }
    if ($account -notmatch '^DU[0-9]+$') {
        throw "PAPER_DESK_ACCOUNT (User-scope) must match DU####### (paper account id). It is missing or malformed. Run: setx PAPER_DESK_ACCOUNT <paper-account-id>"
    }
    Write-Host "Environment safety: PAPER_TRADING=true, DRY_RUN_MODE=false, PAPER_DESK_ENABLE=YES, PAPER_DESK_ACCOUNT=<set, DU-format>."
}

function New-WeekdayTimeTriggers {
    param(
        [Parameter(Mandatory = $true)][string[]]$Times
    )
    # One weekly Mon-Fri trigger per fire time (explicit + reliable, same shape
    # as the IRS Confirmation task in install_windows_scheduled_tasks.ps1).
    foreach ($t in $Times) {
        $parts = $t.Split(":")
        $at = [datetime]::Today.AddHours([int]$parts[0]).AddMinutes([int]$parts[1])
        New-ScheduledTaskTrigger -Weekly -WeeksInterval 1 -DaysOfWeek Monday, Tuesday, Wednesday, Thursday, Friday -At $at
    }
}

function New-TaskSettings {
    param([Parameter(Mandatory = $true)][TimeSpan]$ExecutionTimeLimit)
    New-ScheduledTaskSettingsSet `
        -MultipleInstances IgnoreNew `
        -ExecutionTimeLimit $ExecutionTimeLimit `
        -AllowStartIfOnBatteries `
        -DontStopIfGoingOnBatteries `
        -StartWhenAvailable
}

function Register-PaperDeskTask {
    param(
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)]$Action,
        [Parameter(Mandatory = $true)]$Trigger,
        [Parameter(Mandatory = $true)]$Settings,
        [Parameter(Mandatory = $true)]$Principal,
        [Parameter(Mandatory = $true)][string]$Description
    )
    if ($Name -notlike "Paper Desk - *") {
        throw "Refusing to manage task outside the 'Paper Desk - *' namespace: $Name"
    }
    $existing = Get-ScheduledTask -TaskName $Name -ErrorAction SilentlyContinue
    if ($existing) {
        Write-Host "Updating existing task: $Name"
    }
    $task = New-ScheduledTask -Action $Action -Trigger $Trigger -Settings $Settings -Principal $Principal -Description $Description
    Register-ScheduledTask -TaskName $Name -InputObject $task -Force | Out-Null
    Write-Host "Registered: $Name"
}

# --------------------------------------------------------------------------- #

$paths = Resolve-ProjectPaths
$projectRoot = $paths.ProjectRoot
$pythonExecutable = $paths.PythonExecutable

Assert-TimeZone
Assert-EnvironmentSafety -ProjectRoot $projectRoot

$userId = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal = New-ScheduledTaskPrincipal -UserId $userId -LogonType Interactive -RunLevel Limited

$workerAction = New-ScheduledTaskAction `
    -Execute $pythonExecutable `
    -Argument "-B -m src.paper_desk.services auto-worker" `
    -WorkingDirectory $projectRoot

$scanAction = New-ScheduledTaskAction `
    -Execute $pythonExecutable `
    -Argument "-B -m src.paper_desk.services auto-scan" `
    -WorkingDirectory $projectRoot

$workerTriggers = New-WeekdayTimeTriggers -Times @("09:15", "09:30", "09:45", "10:00", "10:15")
$scanTriggers = New-WeekdayTimeTriggers -Times @("16:15", "16:45", "17:15", "17:45", "18:15", "18:45", "19:15", "19:45", "20:15")

$workerSettings = New-TaskSettings -ExecutionTimeLimit (New-TimeSpan -Hours 8)
$scanSettings = New-TaskSettings -ExecutionTimeLimit (New-TimeSpan -Hours 1)

try {
    Register-PaperDeskTask `
        -Name "Paper Desk - Worker" `
        -Action $workerAction `
        -Trigger $workerTriggers `
        -Settings $workerSettings `
        -Principal $principal `
        -Description "Readiness-gated autonomous launch of the LP/PRB paper worker (bracket orders on the paper account). Fails closed; IgnoreNew prevents double-launch. Logs to runtime/paper_desk/auto.log."

    Register-PaperDeskTask `
        -Name "Paper Desk - Evening Scan" `
        -Action $scanAction `
        -Trigger $scanTriggers `
        -Settings $scanSettings `
        -Principal $principal `
        -Description "Readiness-gated nightly LP/PRB plan scan. Skips until bars are fresh through today, then plans once. Logs to runtime/paper_desk/auto.log."
} catch {
    Write-Error "Task registration failed: $($_.Exception.Message)"
    Write-Host ""
    Write-Host "If this was an access-denied error, re-run this script from an ELEVATED PowerShell:"
    Write-Host "  Start-Process powershell -Verb RunAs -ArgumentList '-NoProfile -ExecutionPolicy Bypass -File ""$PSCommandPath""'"
    throw
}

# --------------------------------------------------------------------------- #

$managed = @(Get-ScheduledTask -TaskName "Paper Desk - *" | Sort-Object TaskName)
if ($managed.Count -ne 2) {
    throw "Expected exactly 2 Paper Desk tasks, found $($managed.Count)."
}

$summary = @(
    foreach ($t in $managed) {
        $info = Get-ScheduledTaskInfo -TaskName $t.TaskName
        $action = $t.Actions | Select-Object -First 1
        [pscustomobject]@{
            TaskName      = $t.TaskName
            State         = $t.State
            Execute       = $action.Execute
            Arguments     = $action.Arguments
            WorkingDir    = $action.WorkingDirectory
            TriggerCount  = @($t.Triggers).Count
            RunAsUser     = $t.Principal.UserId
            RunLevel      = $t.Principal.RunLevel
            LogonType     = $t.Principal.LogonType
            MultipleInst  = $t.Settings.MultipleInstances
            TimeLimit     = $t.Settings.ExecutionTimeLimit
            NextRunTime   = $info.NextRunTime
        }
    }
)

$runtimeDir = Join-Path $projectRoot "memory\runtime"
New-Item -ItemType Directory -Path $runtimeDir -Force | Out-Null
$summaryPath = Join-Path $runtimeDir "paper_desk_scheduled_tasks_summary.json"
$summary | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $summaryPath -Encoding UTF8

Write-Host ""
Write-Host "Installed 2 Paper Desk scheduled tasks (autonomy mode)."
Write-Host "Project root : $projectRoot"
Write-Host "Python       : $pythonExecutable"
Write-Host "Run-as user  : $userId (Interactive, Limited - runs only while logged on)"
Write-Host "Timezone     : $((Get-TimeZone).Id)"
Write-Host "Audit log    : runtime\paper_desk\auto.log"
Write-Host "Summary      : $summaryPath"
Write-Host ""
Write-Host "Disable temporarily : Disable-ScheduledTask -TaskName 'Paper Desk - Worker'"
Write-Host "Remove              : Unregister-ScheduledTask -TaskName 'Paper Desk - Worker' -Confirm:`$false"
Write-Host ""
$summary | Format-Table -AutoSize -Wrap