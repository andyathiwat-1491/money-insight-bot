param([switch]$EnableReceiptWrites,[switch]$Automatic,[switch]$EnrollAutostart,[ValidatePattern('^[1-9][0-9]{0,19}$')][string]$MainDiscordOwnerId)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$listener = Join-Path $PSScriptRoot 'main_discord_local.py'
$vault = Join-Path $env:LOCALAPPDATA 'MoneyInsightRecovery\TestReport'
$receiptVault = Join-Path $env:LOCALAPPDATA 'MoneyInsightRecovery\ReceiptRuntime'
$bindingPath = Join-Path $receiptVault 'MAIN_RECEIPT_BINDING.dpapi'
$python = Join-Path $root '.venv\Scripts\python.exe'
$fields = @('SUPABASE_PROD_PROJECT_REF','SUPABASE_PROD_URL','SUPABASE_PROD_PUBLISHABLE_KEY',
    'DISCORD_PROD_APPLICATION_ID','DISCORD_PROD_BOT_TOKEN')
$env:SPENDING_PROD_WRITES_ENABLED = 'disabled'
$env:SPENDING_PROD_RECEIPT_WRITES_ENABLED = '0'
$env:SPENDING_RECEIPT_READONLY_MAIN = '1'
if ($MainDiscordOwnerId) { $env:DISCORD_PROD_REPORT_OWNER_ID = $MainDiscordOwnerId }
$localArchive = Join-Path $root '.local-archive'
New-Item -ItemType Directory -Force -Path $localArchive | Out-Null
Push-Location -LiteralPath $root
try {
    $other = @(Get-CimInstance Win32_Process | Where-Object {
        $_.Name -match '^python.*\.exe$' -and
        $_.CommandLine -match 'discord_bot\.bot|run_approved_smoke_local|main_discord_local\.py'
    })
    if ($Automatic -and $other.Count) { return }
    if (-not $EnrollAutostart -and @($other | Where-Object { $_.CommandLine -notmatch 'scripts[/\\]main_discord_local\.py' }).Count) {
        throw 'Another bot listener is already running.'
    }
    foreach ($field in $fields) {
        $secret = ConvertTo-SecureString ((Get-Content -LiteralPath (Join-Path $vault "$field.dpapi") -Raw).Trim())
        try { [Environment]::SetEnvironmentVariable($field, [Net.NetworkCredential]::new('', $secret).Password, 'Process') }
        finally { $secret.Dispose() }
    }
    if ($EnableReceiptWrites) {
        $receiptFields = @('MONGODB_PROD_RECEIPT_URI','SUPABASE_PROD_RECEIPT_DB_PASSWORD')
        foreach ($field in $receiptFields) {
            $secret = ConvertTo-SecureString ((Get-Content -LiteralPath (Join-Path $receiptVault "$field.dpapi") -Raw).Trim())
            try { [Environment]::SetEnvironmentVariable($field, [Net.NetworkCredential]::new('', $secret).Password, 'Process') }
            finally { $secret.Dispose() }
        }
        $fields += $receiptFields
        $env:MONGODB_PROD_HOST = (Get-Content -LiteralPath (Join-Path (Split-Path -Parent $receiptVault) 'AtlasRuntime\MONGODB_PROD_HOST') -Raw).Trim()
        $env:SUPABASE_PROD_DB_CA = & $python -B -m scripts.receipt_runtime_ca_local
        if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $env:SUPABASE_PROD_DB_CA -PathType Leaf)) {
            throw 'The approved Supabase CA is unavailable.'
        }
        $env:SPENDING_PROD_RECEIPT_WRITES_ENABLED = '1'
        $atlasUriPath = Join-Path (Split-Path -Parent $receiptVault) 'AtlasRuntime\MONGODB_PROD_URI.dpapi'
        $expenseDbPath = Join-Path (Split-Path -Parent $receiptVault) 'PostgresRuntime\SUPABASE_PROD_DB_PASSWORD.dpapi'
        if ((Test-Path -LiteralPath $atlasUriPath -PathType Leaf) -and (Test-Path -LiteralPath $expenseDbPath -PathType Leaf)) {
            $expenseFiles = @{'MONGODB_PROD_URI' = $atlasUriPath; 'SUPABASE_PROD_DB_PASSWORD' = $expenseDbPath}
            $fields += @($expenseFiles.Keys)
            foreach ($field in $expenseFiles.Keys) {
                $secret = ConvertTo-SecureString ((Get-Content -LiteralPath $expenseFiles[$field] -Raw).Trim())
                try { [Environment]::SetEnvironmentVariable($field, [Net.NetworkCredential]::new('', $secret).Password, 'Process') }
                finally { $secret.Dispose() }
            }
        }
    }
    if ($Automatic) {
        if (-not $EnableReceiptWrites) { throw 'Automatic mode requires its explicit receipt-write scope.' }
        $binding = ConvertTo-SecureString ((Get-Content -LiteralPath $bindingPath -Raw).Trim())
        try { $env:MONEY_INSIGHT_MAIN_RECEIPT_BINDING = [Net.NetworkCredential]::new('', $binding).Password }
        finally { $binding.Dispose() }
        $env:DISCORD_PROD_REPORT_OWNER_ID = [string](ConvertFrom-Json $env:MONEY_INSIGHT_MAIN_RECEIPT_BINDING).actor
        & $python -B -u $listener | Tee-Object -FilePath (Join-Path $localArchive 'production-discord-receipt-main-autostart.log') -Append
        exit $LASTEXITCODE
    }
    if ($EnrollAutostart -and (Test-Path -LiteralPath $bindingPath)) {
        & (Join-Path $PSScriptRoot 'Register-MainReceiptAutostart.ps1')
        return
    }
    if (-not $env:DISCORD_PROD_REPORT_OWNER_ID) { throw 'Provide the configured MAIN Discord owner ID.' }
    $secret = Read-Host -Prompt 'MAIN Supabase email' -AsSecureString
    try { $env:SPENDING_RECEIPT_MAIN_EMAIL = [Net.NetworkCredential]::new('', $secret).Password }
    finally { $secret.Dispose() }
    if ([string]::IsNullOrWhiteSpace($env:SPENDING_RECEIPT_MAIN_EMAIL)) { return }
    $remaining = 3
    do {
        $secret = Read-Host -Prompt 'MAIN Supabase password (Enter with no input to cancel)' -AsSecureString
        try { $env:SPENDING_RECEIPT_MAIN_PASSWORD = [Net.NetworkCredential]::new('', $secret).Password }
        finally { $secret.Dispose() }
        if ([string]::IsNullOrWhiteSpace($env:SPENDING_RECEIPT_MAIN_PASSWORD)) { return }
        if ($EnrollAutostart) { $env:MONEY_INSIGHT_ENROLL_MAIN_RECEIPT = '1' }
        foreach ($process in $other) {
            if ($EnrollAutostart) { break }
            if ($process.ParentProcessId -notin $other.ProcessId -and (Get-Process -Id $process.ProcessId -ErrorAction SilentlyContinue)) {
                & taskkill.exe /PID $process.ProcessId /T /F | Out-Null
                if ($LASTEXITCODE -ne 0) { throw 'Previous receipt listener did not stop.' }
            }
        }
        if ($EnrollAutostart) {
            & $python -B -u $listener
        } else {
            & $python -B -u $listener | Tee-Object -FilePath (Join-Path $localArchive 'production-discord-receipt-main.log') -Append
        }
        $result = $LASTEXITCODE
        Remove-Item Env:SPENDING_RECEIPT_MAIN_PASSWORD -ErrorAction SilentlyContinue
        if ($result -eq 31) {
            $remaining--
            if ($remaining -gt 0) {
                Write-Host "MAIN login was rejected. Try the password again in this window. Attempts remaining: $remaining."
                if ($remaining -eq 1 -and (Read-Host 'Press Enter to keep the email or type E to change it') -ieq 'E') {
                    $secret = Read-Host -Prompt 'MAIN Supabase email' -AsSecureString
                    try { $env:SPENDING_RECEIPT_MAIN_EMAIL = [Net.NetworkCredential]::new('', $secret).Password }
                    finally { $secret.Dispose() }
                    if ([string]::IsNullOrWhiteSpace($env:SPENDING_RECEIPT_MAIN_EMAIL)) { return }
                }
            }
        }
    } while ($result -eq 31 -and $remaining -gt 0)
    if ($result -eq 0 -and $EnrollAutostart) {
        & (Join-Path $PSScriptRoot 'Register-MainReceiptAutostart.ps1')
    }
    if ($result -ne 0) { Write-Host 'MAIN receipt listener did not start. See the status above.' }
}
finally {
    foreach ($field in ($fields + @('SUPABASE_PROD_DB_CA','SPENDING_RECEIPT_MAIN_EMAIL','SPENDING_RECEIPT_MAIN_PASSWORD',
        'MONEY_INSIGHT_MAIN_RECEIPT_BINDING','MONEY_INSIGHT_ENROLL_MAIN_RECEIPT'))) {
        [Environment]::SetEnvironmentVariable($field, $null, 'Process')
    }
    Pop-Location
}
