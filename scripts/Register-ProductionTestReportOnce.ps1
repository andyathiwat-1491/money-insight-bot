[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$name = 'Money Insight TEST Report 2026-12-01'
$safe = Join-Path $env:LOCALAPPDATA 'MoneyInsightRecovery\TestReport'
$root = Split-Path -Parent $PSScriptRoot
$runner = Join-Path $PSScriptRoot 'Invoke-ProductionDailyReport.ps1'
$bangkok = [TimeZoneInfo]::FindSystemTimeZoneById('SE Asia Standard Time')
$bangkokTime = [DateTime]::new(2026, 12, 1, 23, 59, 0, [DateTimeKind]::Unspecified)
$utc = [TimeZoneInfo]::ConvertTimeToUtc($bangkokTime, $bangkok)
if ([DateTime]::UtcNow -ge $utc) { throw 'The approved Bangkok trigger time has passed.' }

$needed = @(
    'SUPABASE_PROD_PROJECT_REF', 'SUPABASE_PROD_URL', 'SUPABASE_PROD_PUBLISHABLE_KEY',
    'SUPABASE_PROD_REPORT_OWNER_UUID', 'SUPABASE_PROD_REPORT_EMAIL',
    'SUPABASE_PROD_REPORT_PASSWORD', 'DISCORD_PROD_REPORT_OWNER_ID',
    'DISCORD_PROD_BOT_TOKEN', 'DISCORD_PROD_APPLICATION_ID', 'SPENDING_PROD_REPORT_SCHEDULE_ENABLED'
)
foreach ($key in $needed) {
    $file = Join-Path $safe "$key.dpapi"
    if (-not (Test-Path -LiteralPath $file -PathType Leaf)) {
        throw 'The validated TEST report vault is incomplete.'
    }
    $value = ConvertTo-SecureString ((Get-Content -LiteralPath $file -Raw).Trim())
    try {
        if ($value.Length -eq 0) { throw 'A report credential is empty.' }
    } finally { $value.Dispose() }
}

$user = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-ScheduledTaskPrincipal -UserId $user.Name -LogonType Interactive -RunLevel Limited
$trigger = New-ScheduledTaskTrigger -Once -At $utc.ToLocalTime()
$arguments = '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "{0}" -SecretDirectory "{1}" -ScheduledTestDate 2026-12-01' -f $runner, $safe
$exe = Join-Path $PSHOME 'powershell.exe'
$action = New-ScheduledTaskAction -Execute $exe -Argument $arguments -WorkingDirectory $root
$options = @{
    MultipleInstances = 'IgnoreNew'
    AllowStartIfOnBatteries = $true
    DontStopIfGoingOnBatteries = $true
    ExecutionTimeLimit = New-TimeSpan -Minutes 2
}
$settings = New-ScheduledTaskSettingsSet @options
$existing = Get-ScheduledTask -TaskName $name -TaskPath '\' -ErrorAction SilentlyContinue
if (-not $existing) {
    $registration = @{ TaskName = $name; TaskPath = '\'; Action = $action; Trigger = $trigger
        Principal = $principal; Settings = $settings }
    Register-ScheduledTask @registration | Out-Null
}
$task = Get-ScheduledTask -TaskName $name -TaskPath '\'
$info = Get-ScheduledTaskInfo -TaskName $name -TaskPath '\'
if (@($task.Triggers).Count -ne 1 -or @($task.Actions).Count -ne 1 -or
    $task.Triggers[0].CimClass.CimClassName -ne 'MSFT_TaskTimeTrigger' -or
    $task.Triggers[0].Repetition.Interval -or -not $task.Triggers[0].Enabled -or
    $task.Actions[0].Execute -ne $exe -or $task.Actions[0].Arguments -ne $arguments -or
    $task.Actions[0].WorkingDirectory -ne $root -or $task.Principal.LogonType -ne 'Interactive' -or
    $task.Principal.UserId -notin @($user.Name, $user.User.Value) -or
    $task.Settings.StartWhenAvailable -or -not $task.Settings.Enabled -or
    $info.NextRunTime.ToUniversalTime() -ne $utc) {
    if (-not $existing) {
        Disable-ScheduledTask -TaskName $name -TaskPath '\' | Out-Null
    }
    throw 'The installed task does not match the approved settings.'
}
Write-Host 'One-time TEST task enabled for 2026-12-01 23:59 Asia/Bangkok. The vault owner must remain signed in and the PC awake.'
