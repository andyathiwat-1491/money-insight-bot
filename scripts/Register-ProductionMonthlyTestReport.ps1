[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$name = 'Money Insight TEST Monthly Discord Report'
$vault = Join-Path $env:LOCALAPPDATA 'MoneyInsightRecovery\TestReport'
$root = Split-Path -Parent $PSScriptRoot
$runner = Join-Path $PSScriptRoot 'Invoke-ProductionDailyReport.ps1'
$exe = Join-Path $PSHOME 'powershell.exe'
$arguments = '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "{0}" -SecretDirectory "{1}" -MonthlyBangkokTime 09:00' -f $runner, $vault
if ([TimeZoneInfo]::Local.Id -ne 'SE Asia Standard Time') {
    throw 'The Windows host must use the Bangkok time zone for this monthly trigger.'
}
$files = @('SUPABASE_PROD_PROJECT_REF', 'SUPABASE_PROD_URL', 'SUPABASE_PROD_PUBLISHABLE_KEY',
    'SUPABASE_PROD_REPORT_OWNER_UUID', 'SUPABASE_PROD_REPORT_EMAIL', 'SUPABASE_PROD_REPORT_PASSWORD',
    'DISCORD_PROD_REPORT_OWNER_ID', 'DISCORD_PROD_BOT_TOKEN', 'DISCORD_PROD_APPLICATION_ID',
    'SPENDING_PROD_REPORT_SCHEDULE_ENABLED')
foreach ($key in $files) {
    $blob = Get-Content -LiteralPath (Join-Path $vault "$key.dpapi") -Raw
    $secret = ConvertTo-SecureString $blob.Trim()
    try {
        if ($secret.Length -eq 0) { throw 'The report vault contains a missing value.' }
        if ($key -eq 'SPENDING_PROD_REPORT_SCHEDULE_ENABLED' -and
            [Net.NetworkCredential]::new('', $secret).Password -ne '1') {
            throw 'Scheduled reports are disabled in the report vault.'
        }
    } finally { $secret.Dispose() }
}

$now = Get-Date
$next = [datetime]::new($now.Year, $now.Month, 1, 9, 0, 0)
if ($next -le $now) { $next = $next.AddMonths(1) }
$user = [Security.Principal.WindowsIdentity]::GetCurrent()
$service = New-Object -ComObject 'Schedule.Service'
$service.Connect()
$folder = $service.GetFolder('\')
$existing = @($folder.GetTasks(0) | Where-Object Name -eq $name)
if ($existing.Count -eq 0) {
    $definition = $service.NewTask(0)
    $definition.RegistrationInfo.Description = 'Send the previous Bangkok calendar month to the verified TEST Discord owner.'
    $definition.Principal.UserId = $user.User.Value
    $definition.Principal.LogonType = 3 # Interactive token for the DPAPI vault owner.
    $definition.Principal.RunLevel = 0
    $definition.Settings.Enabled = $true
    $definition.Settings.StartWhenAvailable = $false
    $definition.Settings.DisallowStartIfOnBatteries = $false
    $definition.Settings.StopIfGoingOnBatteries = $false
    $definition.Settings.ExecutionTimeLimit = 'PT5M'
    $definition.Settings.MultipleInstances = 2 # Ignore a new instance while one is running.
    $trigger = $definition.Triggers.Create(4) # Calendar monthly.
    $trigger.StartBoundary = $next.ToString('yyyy-MM-ddTHH:mm:ss')
    $trigger.DaysOfMonth = 1
    $trigger.MonthsOfYear = 4095
    $trigger.Enabled = $true
    $action = $definition.Actions.Create(0)
    $action.Path = $exe
    $action.Arguments = $arguments
    $action.WorkingDirectory = $root
    $null = $folder.RegisterTaskDefinition($name, $definition, 2, $user.User.Value, $null, 3)
}
$registered = $folder.GetTask($name)
$actual = $registered.Definition
$trigger = $actual.Triggers.Item(1)
$action = $actual.Actions.Item(1)
$principalId = $actual.Principal.UserId
$principalSid = if ($principalId -match '^S-1-') {
    [Security.Principal.SecurityIdentifier]::new($principalId)
} else {
    [Security.Principal.NTAccount]::new($principalId).Translate([Security.Principal.SecurityIdentifier])
}
if ($actual.Triggers.Count -ne 1 -or $actual.Actions.Count -ne 1 -or
    $trigger.Type -ne 4 -or $trigger.DaysOfMonth -ne 1 -or $trigger.MonthsOfYear -ne 4095 -or
    -not $trigger.Enabled -or $trigger.Repetition.Interval -or
    $actual.Principal.LogonType -ne 3 -or $actual.Principal.RunLevel -ne 0 -or
    $principalSid.Value -ne $user.User.Value -or
    $action.Path -ne $exe -or $action.Arguments -ne $arguments -or $action.WorkingDirectory -ne $root -or
    $actual.Settings.StartWhenAvailable -or $actual.Settings.MultipleInstances -ne 2 -or
    $registered.NextRunTime -ne $next) {
    if ($existing.Count -eq 0) { $registered.Enabled = $false }
    throw 'Monthly task verification failed.'
}
$registered.Enabled = $true
if (-not $folder.GetTask($name).Enabled) { throw 'Monthly task could not be enabled.' }
Write-Host ('Monthly task enabled. Verified DPAPI account, action and trigger. Next run: {0:yyyy-MM-dd HH:mm} Asia/Bangkok.' -f $registered.NextRunTime)
