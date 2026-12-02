$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$launcher = Join-Path $PSScriptRoot 'Start-MainReceiptPreview.ps1'
$binding = Join-Path $env:LOCALAPPDATA 'MoneyInsightRecovery\ReceiptRuntime\MAIN_RECEIPT_BINDING.dpapi'
$name = 'Money Insight MAIN Receipt Bot'
if (-not (Test-Path -LiteralPath $binding -PathType Leaf)) { throw 'Verified MAIN binding is missing.' }
$user = [Security.Principal.WindowsIdentity]::GetCurrent()
$arguments = '-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File "{0}" -EnableReceiptWrites -Automatic' -f $launcher
$exe = Join-Path $PSHOME 'powershell.exe'
$recovery = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 5)
$recovery.Repetition.StopAtDurationEnd = $false
$existing = Get-ScheduledTask -TaskName $name -TaskPath '\' -ErrorAction SilentlyContinue
if (-not $existing) {
    $registration = @{
        TaskName = $name
        TaskPath = '\'
        Action = New-ScheduledTaskAction -Execute $exe -Argument $arguments -WorkingDirectory $root
        Trigger = @((New-ScheduledTaskTrigger -AtLogOn -User $user.Name), $recovery)
        Principal = New-ScheduledTaskPrincipal -UserId $user.Name -LogonType Interactive -RunLevel Limited
        Settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
    }
    Register-ScheduledTask @registration | Out-Null
}
$task = Get-ScheduledTask -TaskName $name -TaskPath '\'
$principalId = $task.Principal.UserId
$sid = if ($principalId -match '^S-1-') { $principalId } else {
    [Security.Principal.NTAccount]::new($principalId).Translate([Security.Principal.SecurityIdentifier]).Value
}
$logonTriggers = @($task.Triggers | Where-Object { $_.CimClass.CimClassName -eq 'MSFT_TaskLogonTrigger' -and $_.Enabled })
$recoveryTriggers = @($task.Triggers | Where-Object {
    $_.CimClass.CimClassName -eq 'MSFT_TaskTimeTrigger' -and $_.Enabled -and
    $_.Repetition.Interval -eq 'PT5M' -and -not $_.Repetition.Duration -and -not $_.Repetition.StopAtDurationEnd
})
if ( @($task.Actions).Count -ne 1 -or $logonTriggers.Count -ne 1 -or
    $task.Actions[0].Execute -ne $exe -or $task.Actions[0].Arguments -ne $arguments -or
    $task.Actions[0].WorkingDirectory -ne $root -or $sid -ne $user.User.Value -or
    $task.Principal.LogonType -ne 'Interactive' -or
    -not $task.Settings.Enabled -or $task.Settings.MultipleInstances -ne 'IgnoreNew' -or
    (@($task.Triggers).Count -ne 1 -and (@($task.Triggers).Count -ne 2 -or $recoveryTriggers.Count -ne 1))) {
    if (-not $existing) { Disable-ScheduledTask -TaskName $name -TaskPath '\' | Out-Null }
    throw 'MAIN receipt autostart verification failed.'
}
if (@($task.Triggers).Count -eq 1) {
    Set-ScheduledTask -TaskName $name -TaskPath '\' -Trigger @($logonTriggers[0], $recovery) | Out-Null
}
$task = Get-ScheduledTask -TaskName $name -TaskPath '\'
if (-not ($task.Triggers | Where-Object {
    $_.CimClass.CimClassName -eq 'MSFT_TaskTimeTrigger' -and $_.Enabled -and
    $_.Repetition.Interval -eq 'PT5M' -and -not $_.Repetition.Duration -and -not $_.Repetition.StopAtDurationEnd
})) { throw 'MAIN receipt recovery trigger verification failed.' }
Write-Host 'PASS: MAIN receipt autostart enabled at sign-in, with recovery every five minutes.'
