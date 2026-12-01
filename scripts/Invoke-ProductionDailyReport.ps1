[CmdletBinding(DefaultParameterSetName = 'Scheduled')]
param(
    [Parameter(Mandatory)]
    [string]$SecretDirectory,

    [Parameter(Mandatory, ParameterSetName = 'Preview')]
    [ValidatePattern('^[0-9]{4}-[0-9]{2}-[0-9]{2}$')]
    [string]$PreviewDate,

    [Parameter(Mandatory, ParameterSetName = 'Test')]
    [ValidatePattern('^[0-9]{4}-[0-9]{2}-[0-9]{2}$')]
    [string]$ApprovedTestDate
)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$python = Join-Path $projectRoot '.venv\Scripts\python.exe'
$directory = (Resolve-Path -LiteralPath $SecretDirectory).ProviderPath
$keys = @(
    'SUPABASE_PROD_PROJECT_REF', 'SUPABASE_PROD_URL', 'SUPABASE_PROD_PUBLISHABLE_KEY',
    'SUPABASE_PROD_REPORT_OWNER_UUID', 'SUPABASE_PROD_REPORT_EMAIL',
    'SUPABASE_PROD_REPORT_PASSWORD', 'DISCORD_PROD_REPORT_OWNER_ID'
)
if ($PSCmdlet.ParameterSetName -ne 'Preview') {
    $keys += 'DISCORD_PROD_BOT_TOKEN', 'DISCORD_PROD_APPLICATION_ID'
}
$settings = @{
    SPENDING_PROD_WRITES_ENABLED = 'disabled'
    SPENDING_PROD_REPORT_LEDGER = (Join-Path $directory 'report-delivery.sqlite3')
    SPENDING_PROD_REPORT_SCHEDULE_ENABLED = '0'
    SPENDING_PROD_REPORT_TEST_ENABLED = '0'
}
$arguments = switch ($PSCmdlet.ParameterSetName) {
    'Preview' { '--preview'; $PreviewDate }
    'Test' { $settings.SPENDING_PROD_REPORT_TEST_ENABLED = '1'; '--deliver-test'; $ApprovedTestDate }
    'Scheduled' {
        $keys += 'SPENDING_PROD_REPORT_SCHEDULE_ENABLED'
        '--scheduled'
    }
}
$previous = @{}
Push-Location -LiteralPath $projectRoot
try {
    foreach ($key in $keys) {
        $encrypted = Get-Content -LiteralPath (Join-Path $directory "$key.dpapi") -Raw
        $secret = ConvertTo-SecureString -String $encrypted.Trim()
        try {
            $settings[$key] = [System.Net.NetworkCredential]::new('', $secret).Password
        }
        finally {
            $secret.Dispose()
        }
    }
    foreach ($entry in $settings.GetEnumerator()) {
        $previous[$entry.Key] = [Environment]::GetEnvironmentVariable($entry.Key, 'Process')
        [Environment]::SetEnvironmentVariable($entry.Key, $entry.Value, 'Process')
    }
    & $python -B -m services.production_daily_report @arguments
    if ($LASTEXITCODE -ne 0) { throw "Production report exited with code $LASTEXITCODE." }
}
finally {
    foreach ($entry in $previous.GetEnumerator()) {
        [Environment]::SetEnvironmentVariable($entry.Key, $entry.Value, 'Process')
    }
    $settings.Clear()
    Pop-Location
}
