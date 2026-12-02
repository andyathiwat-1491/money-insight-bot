param([switch]$StartOnly)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'
$runner = Join-Path $PSScriptRoot 'try_main_monthly_n8n_local.py'
$taskName = 'Money Insight MAIN n8n Monthly Reports'
$trial = Join-Path $root '.local-archive\n8n-trial'
$vault = Join-Path $env:LOCALAPPDATA 'MoneyInsightRecovery\ReceiptRuntime\MAIN_MONTHLY_REPORT_AUTH.dpapi'
$account = [Security.Principal.WindowsIdentity]::GetCurrent().Name

if ($StartOnly) {
    & $python -B -u $runner --automatic
    exit $LASTEXITCODE
}
if (-not (Test-Path -LiteralPath $vault -PathType Leaf)) {
    & $python -B -u $runner --enroll-schedule
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

$task = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
$arguments = '-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File "{0}" -StartOnly' -f $PSCommandPath
$exe = Join-Path $PSHOME 'powershell.exe'
if (-not $task) {
    $settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) `
        -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
    Register-ScheduledTask -TaskName $taskName `
        -Action (New-ScheduledTaskAction -Execute $exe -Argument $arguments -WorkingDirectory $root) `
        -Trigger (New-ScheduledTaskTrigger -AtLogOn -User $account) `
        -Principal (New-ScheduledTaskPrincipal -UserId $account -LogonType Interactive -RunLevel Limited) `
        -Settings $settings | Out-Null
    $task = Get-ScheduledTask -TaskName $taskName
}
if ($task.Actions.Count -ne 1 -or $task.Actions[0].Execute -ne $exe -or $task.Actions[0].Arguments -ne $arguments) {
    throw 'The existing monthly scheduler action did not match the new launcher.'
}
if ($task.State -ne 'Running') {
    $listener = netstat.exe -ano -p tcp | Select-String '^\s*TCP\s+127\.0\.0\.1:5678\s+\S+\s+LISTENING\s+(\d+)\s*$' | Select-Object -First 1
    if ($listener) {
        $listenerPid = [int]$listener.Matches[0].Groups[1].Value
        $process = Get-CimInstance Win32_Process -Filter "ProcessId = $listenerPid"
        if ($process.Name -ne 'node.exe' -or -not $process.CommandLine.Contains($trial) -or $process.CommandLine -notmatch '[/\\]n8n[/\\]bin[/\\]n8n.* start') {
            throw 'Port 5678 is owned by another program.'
        }
        Stop-Process -Id $listenerPid
    }
    Start-ScheduledTask -TaskName $taskName
}
Write-Host 'Started the MAIN n8n monthly scheduler. See .local-archive/n8n-trial/delivery.log for readiness.'
